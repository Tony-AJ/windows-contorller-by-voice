# ADR-0004: LLM providers

Status: accepted (2026-12-12)

## Decision
Groq primary (`openai/gpt-oss-120b`; Llama models are no longer listed for this account), Ollama fallback running in Docker (existing container `ollama`, port 11434, `llama3.2:latest`, no extra download to save disk), both via one OpenAI-compatible client with tool calling (`jarvis/llm/providers.py`). A deterministic `MockProvider` for tests and the mock eval suite.

Fallback happens only on errors another provider can fix (unavailable, rate limited, quota, timeout, transient, malformed). Context-too-long does not fall back.

## Why
Groq: very low latency and a free tier, which matters for voice. Ollama: works offline and keeps data local. The laptop has an RTX 2050 with 4 GB VRAM, so local models are limited to about 3–4B parameters; 7–8B would spill to CPU and be too slow for voice.

## Consequences
The small local model is noticeably worse at multi-step tool use. Offline mode will be limited to the fast path and simple single-tool requests.

## Update 2026-12-12: fallback chain
Groq's free tier also limits tokens per day, per model (200k for gpt-oss-120b). After a day of evals the 120b quota ran out
and every call fell through to llama3.2, which is much worse at tool use. `LLM_FALLBACK_PROVIDER` and `LLM_FALLBACK_MODEL`
now take comma-separated lists. The default chain is gpt-oss-120b, then gpt-oss-20b (separate quota, scored 19/20 on the
Phase 4 suite), then llama3.2 in Docker.
- Later the same day the 20b quota ran out as well. `qwen/qwen3.8-27b` (separate quota) was added before llama3.2.
  It scored 9/15 on the Phase 5 suite alone. Its broken tool calls now fall through to the next model, and the agent
  retries once with a hint when every model fails.
