# ADR-0004: LLM providers

Status: accepted (2026-12-12)

## Decision
Groq primary (`openai/gpt-oss-120b`; Llama models are no longer listed for this account), Ollama fallback running in Docker (existing container `ollama`, port 11434, `llama3.2:latest`, no extra download to save disk), both via one OpenAI-compatible client with tool calling (`jarvis/llm/providers.py`). A deterministic `MockProvider` for tests and the mock eval suite.

Fallback happens only on errors another provider can fix (unavailable, rate limited, quota, timeout, transient, malformed). Context-too-long does not fall back.

## Why
Groq: very low latency and a free tier, which matters for voice. Ollama: works offline and keeps data local. The laptop has an RTX 2050 with 4 GB VRAM, so local models are limited to about 3–4B parameters; 7–8B would spill to CPU and be too slow for voice.

## Consequences
The small local model is noticeably worse at multi-step tool use. Offline mode will be limited to the fast path and simple single-tool requests.
