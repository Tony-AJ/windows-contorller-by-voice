# ADR-0005: Take from hybrid-rag-and-rlm by copying, never linking

Status: accepted (2026-12-12)

## Decision
`../hybrid-rag-and-rlm` is a separate project. This project never imports it, edits it, or runs it as a service. Useful code is copied in, adapted, and each copied module's docstring names its origin and what changed.

Copied so far:
- `app/llm/providers.py` -> `jarvis/llm/providers.py` (chat + tool calling)
- `app/reasoning/untrusted.py` -> `jarvis/security/untrusted.py` (tool observations)
- bounded loop pattern (`app/reasoning/loop.py`) -> `jarvis/orchestrator/agent_loop.py`
- benchmark harness pattern -> `evals/runner.py`

## Why
The two projects evolve independently; a dependency would couple their release cycles and let a change there break this assistant silently.
