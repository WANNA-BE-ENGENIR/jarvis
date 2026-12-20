# JARVIS — Identified Improvements

_Analyzed: 2026-05-31_

---

## The 3 Improvements

### 1. Incremental indexing in `rag_index.py` ✅ IMPLEMENTED

**Problem:** Every run of `rag_index.py` re-embeds the entire vault from scratch — including files that
have not changed since the last run. For a vault with hundreds of notes, this means minutes of Ollama
calls just to pick up one new file. Embedding calls are the bottleneck: each round-trip to Ollama
takes ~0.5–2 s per chunk.

**Solution:** Added a JSON cache (`.rag_index_cache.json`) that stores the `mtime` and the list of
ChromaDB chunk IDs for every indexed file. On each subsequent run:
- Files whose `mtime` has not changed are skipped entirely.
- Files that are new or modified are re-embedded; their old chunks are deleted from ChromaDB first.
- Files that were deleted from the vault are purged from ChromaDB automatically.
- `--reset` clears the cache and triggers a full re-index.

**Impact:** After the initial index, subsequent runs only process the delta. A vault with 200 notes
where 2 changed goes from ~10 minutes → ~10 seconds.

**Files changed:** `rag_index.py`

---

### 2. LLM synthesis in `rag_query.py` ✅ IMPLEMENTED (2026-12-20)

**Problem:** `rag_query.py` retrieves the top-K chunks from ChromaDB and prints them raw. The user
must read all chunks themselves to extract an answer. This is semantic search, not RAG.

**Solution:** After retrieving chunks, pipe them as context into a local Ollama chat call
(`qwen2.5:7b` or configurable). Return the synthesized answer above the source citations. Add
`--no-llm` flag to preserve the current raw-chunk output for debugging.

**Estimated effort:** ~30 lines added to `rag_query.py`.

---

### 3. Parallel embedding in `rag_index.py` ✅ IMPLEMENTED (2026-12-20)

**Problem:** `embed()` calls Ollama one chunk at a time in a serial loop. Each call blocks on
network I/O while Ollama is idle for the next chunk.

**Solution:** Use `concurrent.futures.ThreadPoolExecutor` to issue multiple embedding requests
concurrently. Ollama handles concurrent requests; typical speedup is 3–8× on full re-indexes.

**Note:** Improvement 1 (incremental indexing) makes this less urgent — re-runs rarely touch many
files after the first index. But it would still benefit the initial `--reset` run significantly.

**Estimated effort:** ~10 lines changed in `embed()`.

---

## Implementation Detail: Incremental Indexing

### Cache format (`.rag_index_cache.json`)

```json
{
  "Folder/Note title.md": {
    "mtime": 1748700000.123,
    "chunk_ids": [
      "Folder/Note title.md::chunk0",
      "Folder/Note title.md::chunk1"
    ]
  }
}
```

The key is the path relative to `VAULT_PATH`. `mtime` is the raw float from `Path.stat().st_mtime`.

### Behavior matrix

| Scenario | Action |
|---|---|
| File mtime unchanged | Skip — print "unchanged, skipped" |
| File is new | Embed all chunks, write to cache |
| File mtime changed | Delete old chunk IDs from ChromaDB, re-embed, update cache |
| File deleted from vault | Delete chunk IDs from ChromaDB, remove from cache |
| `--reset` flag | Delete ChromaDB collection, delete cache file, full re-index |

### Backward compatibility

- `--reset` behavior is unchanged.
- The cache file is local and gitignored-friendly (add `.rag_index_cache.json` to `.gitignore`).
- If the cache is absent or corrupt, `load_cache()` returns `{}` and the run behaves like a fresh index.

---

## 2026-12-20 update

- **rag_query.py** now calls Ollama `/api/chat` (`qwen2.5:7b`, `--model` to override) with the
  retrieved chunks as numbered excerpts and prints an answer with `[n]` citations above the source
  list. `--no-llm` keeps the old raw-chunk output. If the LLM call fails it falls back to raw chunks.
- **rag_index.py** `embed()` uses a `ThreadPoolExecutor` (default 4 workers, `--workers N`,
  `--workers 1` = serial). Output order is preserved.
- **docker-compose.yml**: ChromaDB volume moved from `/chroma/chroma` to `/data`. Chroma 1.x
  persists to `/data`, so the old mount was why the index disappeared after every restart.
  Apply with `docker compose up -d chromadb` and run `python rag_index.py --reset` once
  (the old cache points at chunks that no longer exist).
- **tests/test_rag.py**: offline unit tests (Ollama/ChromaDB mocked):
  `python -m unittest tests.test_rag -v`.
