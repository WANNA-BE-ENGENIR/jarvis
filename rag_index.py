"""
Indexes the "DIE TRYING" Obsidian vault into ChromaDB using Ollama embeddings.

Usage:
    python rag_index.py           # incremental: only indexes new/changed files
    python rag_index.py --reset   # wipe the collection and re-index from scratch
    python rag_index.py --workers 8   # more concurrent embedding requests
"""

import argparse
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import chromadb
import requests

# ── Config ────────────────────────────────────────────────────────────────────
VAULT_PATH = Path(r"C:\Users\Uporabnik\Documents\DIE TRYING")
CHROMA_URL = "http://localhost:8000"
OLLAMA_URL = "http://localhost:11434"
EMBED_MODEL = "nomic-embed-text"
COLLECTION  = "obsidian_vault"
CHUNK_TOKENS   = 500
OVERLAP_TOKENS = 50
CACHE_FILE = Path(__file__).parent / ".rag_index_cache.json"
EMBED_WORKERS  = 4   # concurrent Ollama embedding requests (override with --workers)
# ──────────────────────────────────────────────────────────────────────────────


def load_cache() -> dict:
    """Load mtime+chunk_ids cache. Returns {} if absent or corrupt."""
    if not CACHE_FILE.exists():
        return {}
    try:
        return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_cache(cache: dict) -> None:
    CACHE_FILE.write_text(json.dumps(cache, indent=2), encoding="utf-8")


def find_markdown_files(vault: Path) -> list[Path]:
    files = sorted(vault.rglob("*.md"))
    # Skip Obsidian system folders
    return [f for f in files if ".obsidian" not in f.parts]


def tokenize(text: str) -> list[str]:
    """Rough whitespace tokenizer — fast, no dependencies."""
    return text.split()


def chunk_text(text: str, chunk_size: int = CHUNK_TOKENS, overlap: int = OVERLAP_TOKENS) -> list[str]:
    tokens = tokenize(text)
    if not tokens:
        return []
    chunks, start = [], 0
    while start < len(tokens):
        end = min(start + chunk_size, len(tokens))
        chunks.append(" ".join(tokens[start:end]))
        if end == len(tokens):
            break
        start += chunk_size - overlap
    return chunks


def _embed_one(text: str) -> list[float]:
    resp = requests.post(
        f"{OLLAMA_URL}/api/embeddings",
        json={"model": EMBED_MODEL, "prompt": text},
        timeout=60,
    )
    resp.raise_for_status()
    return resp.json()["embedding"]


def embed(texts: list[str], workers: int = EMBED_WORKERS) -> list[list[float]]:
    """Call Ollama embeddings endpoint concurrently; returns one vector per text, in order."""
    if workers <= 1 or len(texts) <= 1:
        return [_embed_one(t) for t in texts]
    with ThreadPoolExecutor(max_workers=min(workers, len(texts))) as pool:
        return list(pool.map(_embed_one, texts))


def sanitize_id(raw: str) -> str:
    """ChromaDB IDs must contain only printable ASCII; strip the rest."""
    return re.sub(r"[^\x20-\x7E]", "_", raw)


def main(reset: bool = False, workers: int = EMBED_WORKERS) -> None:
    # ── Preflight checks ──────────────────────────────────────────────────────
    if not VAULT_PATH.exists():
        sys.exit(f"Vault not found: {VAULT_PATH}")

    print("Checking Ollama …", end=" ", flush=True)
    try:
        requests.get(f"{OLLAMA_URL}/api/tags", timeout=5).raise_for_status()
        print("OK")
    except Exception as exc:
        sys.exit(f"Ollama unreachable: {exc}")

    print("Checking ChromaDB …", end=" ", flush=True)
    try:
        client = chromadb.HttpClient(host="localhost", port=8000)
        client.heartbeat()
        print("OK")
    except Exception as exc:
        sys.exit(f"ChromaDB unreachable: {exc}")

    # ── Cache + collection setup ──────────────────────────────────────────────
    if reset:
        try:
            client.delete_collection(COLLECTION)
            print(f"Deleted existing collection '{COLLECTION}'.")
        except Exception:
            pass
        if CACHE_FILE.exists():
            CACHE_FILE.unlink()
            print("Cleared index cache.")

    cache: dict = {} if reset else load_cache()

    collection = client.get_or_create_collection(
        name=COLLECTION,
        metadata={"hnsw:space": "cosine"},
    )

    # If ChromaDB lost its data (e.g. container recreated without a persistent
    # volume) the cache would claim every file is already indexed. Detect that.
    if cache and collection.count() == 0:
        print("Collection is empty but cache is not — ChromaDB was wiped; doing a full re-index.")
        cache = {}

    # ── Index files ───────────────────────────────────────────────────────────
    files = find_markdown_files(VAULT_PATH)
    print(f"\nFound {len(files)} markdown files in vault.\n")

    total_chunks = 0
    skipped_files = 0
    changed_files = 0

    current_keys: set[str] = set()

    for i, path in enumerate(files, 1):
        rel = path.relative_to(VAULT_PATH)
        cache_key = str(rel)
        current_keys.add(cache_key)
        mtime = path.stat().st_mtime

        print(f"[{i:>3}/{len(files)}] {rel}", end=" … ", flush=True)

        # Skip if file is unchanged since last index
        cached = cache.get(cache_key)
        if cached and cached.get("mtime") == mtime:
            total_chunks += len(cached.get("chunk_ids", []))
            print("unchanged, skipped")
            skipped_files += 1
            continue

        text = path.read_text(encoding="utf-8", errors="replace").strip()
        if not text:
            print("empty, skipped")
            skipped_files += 1
            cache.pop(cache_key, None)
            continue

        chunks = chunk_text(text)
        if not chunks:
            print("no tokens, skipped")
            skipped_files += 1
            cache.pop(cache_key, None)
            continue

        # Delete stale chunks for this file before re-indexing
        if cached and cached.get("chunk_ids"):
            try:
                collection.delete(ids=cached["chunk_ids"])
            except Exception:
                pass

        t0 = time.time()
        try:
            vectors = embed(chunks, workers)
        except Exception as exc:
            print(f"embedding error: {exc}")
            skipped_files += 1
            continue

        ids = [sanitize_id(f"{rel}::chunk{j}") for j in range(len(chunks))]
        metadatas = [
            {"source": str(rel), "chunk": j, "file": path.name}
            for j in range(len(chunks))
        ]

        collection.upsert(
            ids=ids,
            embeddings=vectors,
            documents=chunks,
            metadatas=metadatas,
        )

        cache[cache_key] = {"mtime": mtime, "chunk_ids": ids}
        elapsed = time.time() - t0
        total_chunks += len(chunks)
        changed_files += 1
        print(f"{len(chunks)} chunks  ({elapsed:.1f}s)")

    # ── Purge deleted files ───────────────────────────────────────────────────
    deleted_keys = set(cache.keys()) - current_keys
    if deleted_keys:
        for key in deleted_keys:
            old_ids = cache[key].get("chunk_ids", [])
            if old_ids:
                try:
                    collection.delete(ids=old_ids)
                except Exception:
                    pass
            del cache[key]
        print(f"\nPurged {len(deleted_keys)} deleted file(s) from index.")

    save_cache(cache)

    # ── Summary ───────────────────────────────────────────────────────────────
    final_count = collection.count()
    sep = "-" * 50
    print(f"\n{sep}")
    print(f"Indexed (changed): {changed_files}")
    print(f"Skipped (unchanged or empty): {skipped_files}")
    print(f"Total files      : {len(files)}")
    print(f"Total chunks     : {total_chunks}")
    print(f"Docs in ChromaDB : {final_count}")
    print(f"Collection       : '{COLLECTION}'")
    print(sep)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Index Obsidian vault into ChromaDB.")
    parser.add_argument("--reset", action="store_true", help="Delete and recreate the collection before indexing.")
    parser.add_argument("--workers", type=int, default=EMBED_WORKERS,
                        help=f"Concurrent embedding requests (default: {EMBED_WORKERS}; 1 = serial).")
    args = parser.parse_args()
    main(reset=args.reset, workers=args.workers)
