"""
Indexes the "DIE TRYING" Obsidian vault into ChromaDB using Ollama embeddings.

Usage:
    python rag_index.py
    python rag_index.py --reset   # wipe the collection and re-index from scratch
"""

import argparse
import re
import sys
import time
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
# ──────────────────────────────────────────────────────────────────────────────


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


def embed(texts: list[str]) -> list[list[float]]:
    """Call Ollama embeddings endpoint; returns one vector per text."""
    vectors = []
    for text in texts:
        resp = requests.post(
            f"{OLLAMA_URL}/api/embeddings",
            json={"model": EMBED_MODEL, "prompt": text},
            timeout=60,
        )
        resp.raise_for_status()
        vectors.append(resp.json()["embedding"])
    return vectors


def sanitize_id(raw: str) -> str:
    """ChromaDB IDs must contain only printable ASCII; strip the rest."""
    return re.sub(r"[^\x20-\x7E]", "_", raw)


def main(reset: bool = False) -> None:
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

    # ── Collection setup ──────────────────────────────────────────────────────
    if reset:
        try:
            client.delete_collection(COLLECTION)
            print(f"Deleted existing collection '{COLLECTION}'.")
        except Exception:
            pass

    collection = client.get_or_create_collection(
        name=COLLECTION,
        metadata={"hnsw:space": "cosine"},
    )

    # ── Index files ───────────────────────────────────────────────────────────
    files = find_markdown_files(VAULT_PATH)
    print(f"\nFound {len(files)} markdown files in vault.\n")

    total_chunks = 0
    skipped_files = 0

    for i, path in enumerate(files, 1):
        rel = path.relative_to(VAULT_PATH)
        print(f"[{i:>3}/{len(files)}] {rel}", end=" … ", flush=True)

        text = path.read_text(encoding="utf-8", errors="replace").strip()
        if not text:
            print("empty, skipped")
            skipped_files += 1
            continue

        chunks = chunk_text(text)
        if not chunks:
            print("no tokens, skipped")
            skipped_files += 1
            continue

        t0 = time.time()
        try:
            vectors = embed(chunks)
        except Exception as exc:
            print(f"embedding error: {exc}")
            skipped_files += 1
            continue

        ids = [
            sanitize_id(f"{rel}::chunk{j}")
            for j in range(len(chunks))
        ]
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

        elapsed = time.time() - t0
        total_chunks += len(chunks)
        print(f"{len(chunks)} chunks  ({elapsed:.1f}s)")

    # ── Summary ───────────────────────────────────────────────────────────────
    final_count = collection.count()
    sep = "-" * 50
    print(f"\n{sep}")
    print(f"Indexed files   : {len(files) - skipped_files} / {len(files)}")
    print(f"Total chunks    : {total_chunks}")
    print(f"Docs in ChromaDB: {final_count}")
    print(f"Collection      : '{COLLECTION}'")
    print(sep)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Index Obsidian vault into ChromaDB.")
    parser.add_argument("--reset", action="store_true", help="Delete and recreate the collection before indexing.")
    args = parser.parse_args()
    main(reset=args.reset)
