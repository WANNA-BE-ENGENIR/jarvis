"""
Query the ChromaDB obsidian_vault collection using Ollama embeddings,
then synthesize an answer from the retrieved chunks with a local Ollama chat model.

Usage:
    python rag_query.py "your question here"
    python rag_query.py "your question" --top 5
    python rag_query.py "your question" --model llama3.1:8b
    python rag_query.py "your question" --no-llm      # raw chunks only (debug)
"""

import argparse
import io
import sys

# Force UTF-8 output so Slovenian/special characters print correctly on Windows
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

import requests

CHROMA_HOST = "localhost"
CHROMA_PORT = 8000
OLLAMA_URL  = "http://localhost:11434"
EMBED_MODEL = "nomic-embed-text"
CHAT_MODEL  = "qwen2.5:7b"
COLLECTION  = "obsidian_vault"

SYSTEM_PROMPT = (
    "You are JARVIS, Jakob's personal engineering assistant. "
    "Answer the question using ONLY the knowledge-base excerpts provided. "
    "If the excerpts do not contain the answer, say so plainly instead of guessing. "
    "Cite sources inline as [n] using the excerpt numbers. "
    "Reply in the same language as the question. Be concise."
)


def embed(text: str) -> list[float]:
    resp = requests.post(
        f"{OLLAMA_URL}/api/embeddings",
        json={"model": EMBED_MODEL, "prompt": text},
        timeout=60,
    )
    resp.raise_for_status()
    return resp.json()["embedding"]


def build_context(docs: list[str], metadatas: list[dict]) -> str:
    parts = []
    for n, (doc, meta) in enumerate(zip(docs, metadatas), 1):
        parts.append(f"[{n}] (source: {meta.get('source', 'unknown')})\n{doc}")
    return "\n\n".join(parts)


def synthesize(query: str, context: str, model: str = CHAT_MODEL) -> str:
    resp = requests.post(
        f"{OLLAMA_URL}/api/chat",
        json={
            "model": model,
            "stream": False,
            "options": {"temperature": 0.2},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": f"Knowledge base excerpts:\n\n{context}\n\nQuestion: {query}"},
            ],
        },
        timeout=300,
    )
    resp.raise_for_status()
    return resp.json()["message"]["content"].strip()


def similarity(dist: float) -> float:
    """ChromaDB cosine distance: 0 = identical, 2 = opposite -> similarity 0..1."""
    return 1 - dist / 2


def main() -> None:
    parser = argparse.ArgumentParser(description="Query the Obsidian vault RAG index.")
    parser.add_argument("query", help="Search query")
    parser.add_argument("--top", type=int, default=3, help="Number of chunks to retrieve (default: 3)")
    parser.add_argument("--model", default=CHAT_MODEL, help=f"Ollama chat model (default: {CHAT_MODEL})")
    parser.add_argument("--no-llm", action="store_true", help="Print raw chunks only, skip LLM synthesis")
    args = parser.parse_args()

    import chromadb  # imported lazily so helpers above are testable without chromadb

    client = chromadb.HttpClient(host=CHROMA_HOST, port=CHROMA_PORT)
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
    sep = "-" * 60

    if not docs:
        print("No results in the index. Run rag_index.py first.")
        return

    if not args.no_llm:
        print(f"Synthesizing answer with {args.model} ...\n")
        try:
            answer = synthesize(args.query, build_context(docs, metadatas), args.model)
            print(sep)
            print("ANSWER")
            print(sep)
            print(answer)
            print()
        except Exception as exc:
            print(f"(LLM synthesis failed: {exc}; showing raw chunks)\n")

    print(f"Sources for: \"{args.query}\"\n")
    for rank, (doc, meta, dist) in enumerate(zip(docs, metadatas, distances), 1):
        source = meta.get("source", "unknown")
        chunk  = meta.get("chunk", "?")
        print(sep)
        print(f"[{rank}]  {source}  (chunk {chunk})  |  score: {similarity(dist):.4f}")
        print(sep)
        if args.no_llm:
            preview = doc if len(doc) <= 400 else doc[:400] + " ..."
            print(preview)
            print()


if __name__ == "__main__":
    main()
