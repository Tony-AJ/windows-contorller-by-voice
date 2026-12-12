# ADR-0007: Local memory and tool retrieval

Status: accepted (2026-12-12)

## Context

Phase 1 sent every tool schema (28 once memory tools exist) on every LLM call (~1390 input tokens). Groq's free tier allows 8000 tokens a minute, so
that cost was the main source of waiting. Phase 3 also needs memory: user facts ("my manager is Priya"), the apps, files and
projects on the machine, and past turns. The disk is nearly full, so no Docker vector DB and no torch.

## Decision

- **Storage**: one SQLite file, `.jarvis/memory.sqlite`. It holds items, FTS5 (porter) for keywords, float32 vector blobs
  searched with numpy, a graph `edges` table, a `files` table with trigram FTS, and a key/value table. A few thousand items
  need no ANN index.
- **Embeddings**: `Xenova/bge-small-en-v1.5`, quantized ONNX, run with onnxruntime (32 MB). Loaded from the local cache
  first. If the model is missing, everything still works on keywords alone.
- **Fusion**: `jarvis/memory/fusion.py` is copied from the RAG project's retrieval code (RRF seeds, BFS graph expansion,
  split scoring), per ADR-0005. It is not imported from that project.
- **Tool retrieval**: each tool is indexed with its description and example requests, plus `related` edges within groups
  (files, windows, devices, memory). Each request gets the top 8 tools; `run_powershell` is always included.
- **Facts**: (subject, relation, value) triples linked through entity nodes. A new value replaces the old one for the same
  subject and relation. Recall expands two hops, but not through the user node, which every fact hangs off.
- **System index**: apps, known folders (max depth 7, 150k files, junk folders skipped) and projects found by marker files.
  It is rebuilt in the background when older than 6 hours. Spoken file names ("notes dot text") are normalised before fuzzy
  matching, and a missing path returns "did you mean" suggestions.
- **Safety**: everything recalled goes into a `<memory trust="untrusted">` block and through `neutralise`, the same as tool
  observations. Memory never grants permissions; the policy gate is unchanged.

## Consequences

- Tool recall was 100% on 60 labelled requests at k=8. Input tokens per call fell to ~990, and the fast path saves more.
- The index holds file names and paths, not file contents. It stays on the laptop and is gitignored.
- Weakness: the model sometimes ignores a recalled preference (the music-app eval). Phase 4's planner should resolve
  preferences before acting.
- The memory file can be deleted at any time; `jarvis --reindex` rebuilds the system part.
