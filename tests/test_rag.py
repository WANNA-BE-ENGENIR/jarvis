"""Offline tests for rag_index / rag_query helpers (Ollama + ChromaDB mocked)."""
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.modules.setdefault("chromadb", types.ModuleType("chromadb"))

import rag_index  # noqa: E402


class FakeResp:
    def __init__(self, payload):
        self._p = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._p


class ChunkTests(unittest.TestCase):
    def test_overlap(self):
        text = " ".join(str(i) for i in range(1200))
        chunks = rag_index.chunk_text(text, 500, 50)
        self.assertEqual(len(chunks), 3)
        self.assertTrue(chunks[1].startswith("450 "))
        self.assertTrue(chunks[-1].endswith("1199"))

    def test_empty(self):
        self.assertEqual(rag_index.chunk_text("   "), [])

    def test_sanitize(self):
        self.assertEqual(rag_index.sanitize_id("Šola/čas.md"), "_ola/_as.md")


class EmbedTests(unittest.TestCase):
    def _fake_post(self, url, json, timeout):
        time.sleep(0.05)
        return FakeResp({"embedding": [float(len(json["prompt"]))]})

    def test_order_preserved_and_parallel(self):
        texts = ["a" * i for i in range(1, 9)]
        with mock.patch.object(rag_index.requests, "post", side_effect=self._fake_post):
            t0 = time.time()
            out = rag_index.embed(texts, workers=8)
            dt = time.time() - t0
        self.assertEqual(out, [[float(i)] for i in range(1, 9)])
        self.assertLess(dt, 0.3)  # serial would be >= 0.4 s

    def test_serial(self):
        with mock.patch.object(rag_index.requests, "post", side_effect=self._fake_post):
            self.assertEqual(rag_index.embed(["ab"], workers=1), [[2.0]])


class QueryTests(unittest.TestCase):
    def setUp(self):
        import rag_query
        self.rq = rag_query

    def test_context(self):
        ctx = self.rq.build_context(["foo", "bar"], [{"source": "A.md"}, {}])
        self.assertIn("[1] (source: A.md)\nfoo", ctx)
        self.assertIn("[2] (source: unknown)\nbar", ctx)

    def test_similarity(self):
        self.assertAlmostEqual(self.rq.similarity(0.3), 0.85)

    def test_synthesize(self):
        captured = {}

        def fake_post(url, json, timeout):
            captured["url"] = url
            captured["json"] = json
            return FakeResp({"message": {"content": "  answer [1] "}})

        with mock.patch.object(self.rq.requests, "post", side_effect=fake_post):
            out = self.rq.synthesize("q?", "[1] ctx", "m")
        self.assertEqual(out, "answer [1]")
        self.assertTrue(captured["url"].endswith("/api/chat"))
        self.assertEqual(captured["json"]["model"], "m")
        self.assertFalse(captured["json"]["stream"])


if __name__ == "__main__":
    unittest.main()
