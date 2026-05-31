"""
Query the ChromaDB obsidian_vault collection using Ollama embeddings.

Usage:
    python rag_query.py "your question here"
    python rag_query.py "your question" --top 5
"""

import argparse
import sys
import io

# Force UTF-8 output so Slovenian/special characters print correctly on Windows
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

import chromadb
import requests

CHROMA_URL  = "http://localhost:8000"
OLLAMA_URL  = "http://localhost:11434"
EMBED_MODEL = "nomic-embed-text"
COLLECTION  = "obsidian_vault"


def embed(text: str) -> list[float]:
    resp = requests.post(
        f"{OLLAMA_URL}/api/embeddings",
        json={"model": EMBED_MODEL, "prompt": text},
        timeout=60,
    )
    resp.raise_for_status()
    return resp.json()["embedding"]


def main() -> None:
    parser = argparse.ArgumentParser(description="Query the Obsidian vault RAG index.")
    parser.add_argument("query", help="Search query")
    parser.add_argument("--top", type=int, default=3, help="Number of results (default: 3)")
    args = parser.parse_args()

    client = chromadb.HttpClient(host="localhost", port=8000)
    collection = client.get_collection(COLLECTION)

    print(f'Embedding query: "{args.query}" ...')
    vector = embed(args.query)

    results = collection.query(
        query_embeddings=[vector],
        n_results=args.top,
        include=["documents", "metadatas", "distances"],
    )

    docs      = results["documents"][0]
    metadatas = results["metadatas"][0]
    distances = results["distances"][0]

    print(f"\nTop {len(docs)} results for: \"{args.query}\"\n")
    sep = "-" * 60

    for rank, (doc, meta, dist) in enumerate(zip(docs, metadatas, distances), 1):
        # ChromaDB cosine distance: 0 = identical, 2 = opposite
        # Convert to similarity score 0-1
        similarity = 1 - dist / 2
        source = meta.get("source", "unknown")
        chunk  = meta.get("chunk", "?")

        print(sep)
        print(f"#{rank}  {source}  (chunk {chunk})  |  score: {similarity:.4f}")
        print(sep)
        # Print up to 400 chars of the chunk so output stays readable
        preview = doc if len(doc) <= 400 else doc[:400] + " ..."
        print(preview)
        print()


if __name__ == "__main__":
    main()
