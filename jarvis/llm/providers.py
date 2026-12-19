"""LLM provider layer: Groq and Ollama over one OpenAI-compatible client, a mock, a fallback chain.

Copied from hybrid-rag-and-rlm `app/llm/providers.py` and adapted (that project is
not imported or edited; see docs/adr/0005). Changes from the original:

- `chat(messages, tools)` replaces `generate(prompt)`: full message history and
  OpenAI-style tool calling, because the agent acts through tools.
- tool calls come back parsed (`ToolCall` with decoded JSON arguments); arguments
  that are not valid JSON are a `MalformedResponse`, never guessed.
- Groq's `tool_use_failed` (model produced a broken tool call) is a
  `MalformedResponse`, so the fallback chain may try the next provider.
- providers limited to groq, ollama, mock.

Kept: one distinct exception per failure kind, retry with backoff for transient
errors, Retry-After aware waits for per-minute rate limits, daily quota detection,
a thread-safe usage meter, and keys read from the environment and never logged.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

import httpx

DEFAULT_BASE_URLS = {
    "groq": "https://api.groq.com/openai/v1",
    "ollama": "http://localhost:11434/v1",
}
KEY_ENV = {"groq": "GROQ_API_KEY"}
DEFAULT_MODELS = {"groq": "openai/gpt-oss-120b", "ollama": "gemma4:e2b"}  # gemma4: also the vision model, one load
PROVIDERS = ("mock", "groq", "ollama")
RATE_LIMIT_MAX_WAITS = 6
CONTEXT_MARKERS = (
    "context_length_exceeded",
    "context length",
    "maximum context",
    "context window",
    "too many tokens",
    "prompt is too long",
    "reduce the length",
    "request too large",
)


# ================================ Errors ====================================


class LLMError(RuntimeError):
    kind = "llm_error"

    def __init__(self, message: str, provider: str = "", status: int | None = None):
        super().__init__(message)
        self.provider = provider
        self.status = status


class ProviderUnavailable(LLMError):
    kind = "unavailable"


class ContextTooLong(LLMError):
    kind = "context_too_long"


class RateLimited(LLMError):
    kind = "rate_limited"

    def __init__(self, message: str, provider: str = "", retry_after_s: float | None = None):
        super().__init__(message, provider, 429)
        self.retry_after_s = retry_after_s


class QuotaExhausted(LLMError):
    kind = "quota_exhausted"


class ProviderTimeout(LLMError):
    kind = "timeout"


class TransientError(LLMError):
    kind = "transient"


class MalformedResponse(LLMError):
    kind = "malformed"


# Errors after which another provider may succeed.
FALLBACK_ON = (ProviderUnavailable, RateLimited, QuotaExhausted, ProviderTimeout, TransientError, MalformedResponse)


# ================================ Records ===================================


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class Completion:
    text: str
    provider: str
    model: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: float = 0.0
    attempts: int = 1
    finish_reason: str | None = None
    fallback_from: list[str] = field(default_factory=list)

    def record(self) -> dict[str, Any]:
        return asdict(self)

    def assistant_message(self) -> dict[str, Any]:
        """This completion as the assistant turn to append to the history."""
        msg: dict[str, Any] = {"role": "assistant", "content": self.text or ""}
        if self.tool_calls:
            msg["tool_calls"] = [
                {
                    "id": c.id,
                    "type": "function",
                    "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
                }
                for c in self.tool_calls
            ]
        return msg


class UsageMeter:
    """Calls, tokens, latency and errors per provider/model; thread-safe."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.rows: dict[str, dict[str, Any]] = {}

    def _row(self, provider: str, model: str) -> dict[str, Any]:
        return self.rows.setdefault(
            f"{provider}/{model}",
            {
                "provider": provider,
                "model": model,
                "calls": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "latency_ms": 0.0,
                "errors": {},
            },
        )

    def success(self, c: Completion) -> None:
        with self._lock:
            row = self._row(c.provider, c.model)
            row["calls"] += 1
            row["input_tokens"] += c.input_tokens
            row["output_tokens"] += c.output_tokens
            row["latency_ms"] = round(row["latency_ms"] + c.latency_ms, 3)

    def failure(self, provider: str, model: str, kind: str) -> None:
        with self._lock:
            errors = self._row(provider, model)["errors"]
            errors[kind] = errors.get(kind, 0) + 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(list(self.rows.values())))


USAGE = UsageMeter()


# ================================ Helpers ===================================


def retry_after_seconds(headers: httpx.Headers, body: str) -> float | None:
    """Seconds the provider asks us to wait, from Retry-After or a "try again in" hint."""
    raw = headers.get("retry-after")
    if raw:
        try:
            return float(raw)
        except ValueError:
            pass
    match = re.search(r"try again in (?:(\d+)m(?!s))?(?:([\d.]+)(ms|s))?", body)
    if match and (match.group(1) or match.group(2)):
        seconds = float(match.group(1) or 0) * 60
        if match.group(2):
            seconds += float(match.group(2)) / (1000 if match.group(3) == "ms" else 1)
        return seconds
    return None


def is_daily_quota(body: str) -> bool:
    text = body.lower()
    return "per day" in text or "perday" in text or "(tpd)" in text or "(rpd)" in text


# ================================ Providers =================================


class ChatProvider:
    """An OpenAI-compatible `/chat/completions` endpoint over httpx."""

    def __init__(
        self,
        name: str,
        model: str,
        base_url: str | None = None,
        api_key: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = 1024,
        timeout_s: float = 60.0,
        max_retries: int = 2,
        max_rate_limit_wait_s: float = 60.0,
        backoff_s: float = 1.0,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        meter: UsageMeter | None = None,
    ):
        if not model:
            raise ProviderUnavailable(f"no model configured for {name}", name)
        self.name = name
        self.model = model
        self.base_url = (base_url or DEFAULT_BASE_URLS.get(name) or "").rstrip("/")
        if not self.base_url:
            raise ProviderUnavailable(f"no base URL for provider {name}", name)
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout_s = timeout_s
        self.max_retries = max_retries
        self.max_rate_limit_wait_s = max_rate_limit_wait_s
        self.backoff_s = backoff_s
        self.sleep = sleep
        self.meter = meter or USAGE
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = httpx.Client(
            base_url=self.base_url, headers=headers, timeout=httpx.Timeout(timeout_s), transport=transport
        )

    def describe(self) -> dict[str, Any]:
        return {"provider": self.name, "model": self.model, "base_url": self.base_url}

    def body(self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]] | None) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "messages": list(messages),
        }
        if tools:
            body["tools"] = list(tools)
            body["tool_choice"] = "auto"
        return body

    def health(self) -> dict[str, Any]:
        """Reachability, credential and model availability; never raises."""
        out: dict[str, Any] = {"provider": self.name, "model": self.model}
        try:
            response = self._client.get("/models")
            if response.status_code in (401, 403):
                return {**out, "ok": False, "error": "credential rejected"}
            response.raise_for_status()
            ids = [m.get("id") for m in response.json().get("data", [])]
            if self.model not in ids:
                return {**out, "ok": False, "error": f"model not available ({len(ids)} models visible)"}
            return {**out, "ok": True}
        except (httpx.HTTPError, ValueError) as exc:
            return {**out, "ok": False, "error": f"{type(exc).__name__}: unreachable or invalid response"}

    def chat(self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]] | None = None) -> Completion:
        attempts = 0
        waited, rate_waits = 0.0, 0
        last: LLMError | None = None
        payload = self.body(messages, tools)
        while True:
            attempts += 1
            started = time.perf_counter()
            try:
                response = self._client.post("/chat/completions", json=payload)
            except httpx.TimeoutException:
                last = ProviderTimeout(f"{self.name} did not answer within {self.timeout_s:g} s", self.name)
            except httpx.TransportError as exc:
                last = TransientError(f"{self.name} connection failed: {type(exc).__name__}", self.name)
            else:
                latency = (time.perf_counter() - started) * 1000
                outcome = self._interpret(response, latency, attempts)
                if isinstance(outcome, Completion):
                    if tools and not outcome.tool_calls:
                        outcome = recover_text_calls(outcome, {str(t.get("function", t).get("name")) for t in tools})
                    self.meter.success(outcome)
                    return outcome
                if isinstance(outcome, RateLimited):
                    wait = outcome.retry_after_s if outcome.retry_after_s is not None else 2.0 * attempts
                    if rate_waits < RATE_LIMIT_MAX_WAITS and waited + wait <= self.max_rate_limit_wait_s:
                        waited += wait
                        rate_waits += 1
                        self.sleep(wait)
                        continue
                    self.meter.failure(self.name, self.model, outcome.kind)
                    raise outcome
                if not isinstance(outcome, TransientError):
                    self.meter.failure(self.name, self.model, outcome.kind)
                    raise outcome
                last = outcome
            if attempts > self.max_retries:
                self.meter.failure(self.name, self.model, last.kind)
                raise last
            self.sleep(self.backoff_s * (2 ** (attempts - 1)))

    def _interpret(self, response: httpx.Response, latency_ms: float, attempts: int):
        status, text = response.status_code, response.text[:2000]
        if status == 429:
            if is_daily_quota(text):
                return QuotaExhausted(f"{self.name} daily quota reached", self.name, status)
            return RateLimited(
                f"{self.name} rate limit reached", self.name, retry_after_seconds(response.headers, text)
            )
        if status in (400, 413, 422) and any(m in text.lower() for m in CONTEXT_MARKERS):
            return ContextTooLong(f"the prompt does not fit {self.model}'s context window", self.name, status)
        if status == 400 and "tool_use_failed" in text:
            return MalformedResponse(f"{self.name} produced an invalid tool call", self.name, status)
        if status in (401, 403):
            return ProviderUnavailable(f"{self.name} rejected the credential", self.name, status)
        if status == 404:
            return ProviderUnavailable(
                f"{self.name} has no model {self.model!r} (or wrong base URL)", self.name, status
            )
        if status in (408, 409, 425) or status >= 500:
            return TransientError(f"{self.name} returned {status}", self.name, status)
        if status >= 400:
            return ProviderUnavailable(f"{self.name} refused the request ({status})", self.name, status)
        try:
            data = response.json()
            choice = data["choices"][0]
            message = choice["message"]
            content = message.get("content") or ""
            calls = [_parse_call(raw, i) for i, raw in enumerate(message.get("tool_calls") or [])]
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            return MalformedResponse(f"{self.name} returned no usable completion", self.name, status)
        if not isinstance(content, str):
            return MalformedResponse(f"{self.name} returned non-text content", self.name, status)
        usage = data.get("usage") or {}
        return Completion(
            text=content,
            provider=self.name,
            model=str(data.get("model") or self.model),
            tool_calls=calls,
            input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
            latency_ms=round(latency_ms, 3),
            attempts=attempts,
            finish_reason=choice.get("finish_reason"),
        )

    def close(self) -> None:
        self._client.close()


XML_CALL = re.compile(r"<function=([A-Za-z0-9_]+)>(.*?)</function>", re.DOTALL)
XML_PARAM = re.compile(r"<parameter=([A-Za-z0-9_]+)>\s*(.*?)\s*</parameter>", re.DOTALL)
TAGS = re.compile(r"</?tool_call>|^```(?:json)?|```$")


def _xml_value(raw: str) -> Any:
    try:
        return json.loads(raw)  # numbers, booleans, lists
    except ValueError:
        return raw


def recover_text_calls(completion: Completion, offered: set[str]) -> Completion:
    """Some models (qwen, small llama) write the tool call as text instead of making it. Turn that text into the
    call, but only when the whole message is one or more calls to tools that were actually offered."""
    text = completion.text.strip()
    calls: list[ToolCall] = []
    xml = XML_CALL.findall(text)
    if xml and not XML_CALL.sub("", TAGS.sub("", text)).strip():
        for i, (name, body) in enumerate(xml):
            calls.append(ToolCall(f"text_call_{i}", name, {k: _xml_value(v) for k, v in XML_PARAM.findall(body)}))
    elif text.startswith(("{", "<tool_call>", "```")):
        try:
            data = json.loads(TAGS.sub("", text).strip())
        except ValueError:
            return completion
        if isinstance(data, dict) and isinstance(data.get("name"), str):
            args = data.get("arguments", data.get("parameters", {}))
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    return completion
            if isinstance(args, dict):
                calls.append(ToolCall("text_call_0", data["name"], args))
    if not calls or any(c.name not in offered for c in calls):
        return completion
    completion.text = ""
    completion.tool_calls = calls
    return completion


def _parse_call(raw: dict[str, Any], index: int) -> ToolCall:
    fn = raw["function"]
    args = fn.get("arguments") or "{}"
    if isinstance(args, str):
        args = json.loads(args)  # ValueError on bad JSON: treated as malformed by the caller
    if not isinstance(args, dict):
        raise TypeError("tool arguments must be an object")
    return ToolCall(id=str(raw.get("id") or f"call_{index}"), name=str(fn["name"]), arguments=args)


class MockProvider:
    """Deterministic offline provider for tests. Returns scripted completions in order (last repeats).

    Each script item is a string (plain answer) or a dict
    `{"text": ..., "tool_calls": [{"name": ..., "arguments": {...}}]}`.
    """

    def __init__(self, script: Sequence[Any] | None = None, model: str = "mock-1", meter: UsageMeter | None = None):
        self.name, self.model = "mock", model
        self.script = list(script) if script else ["OK."]
        self.calls = 0
        self.requests: list[dict[str, Any]] = []
        self.meter = meter or USAGE

    def describe(self) -> dict[str, Any]:
        return {"provider": "mock", "model": self.model}

    def health(self) -> dict[str, Any]:
        return {"provider": "mock", "model": self.model, "ok": True}

    def chat(self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]] | None = None) -> Completion:
        self.requests.append({"messages": list(messages), "tools": list(tools or [])})
        item = self.script[min(self.calls, len(self.script) - 1)]
        self.calls += 1
        if isinstance(item, str):
            item = {"text": item}
        calls = [
            ToolCall(id=f"mock_{self.calls}_{i}", name=c["name"], arguments=dict(c.get("arguments") or {}))
            for i, c in enumerate(item.get("tool_calls") or [])
        ]
        size = sum(len(str(m.get("content") or "")) for m in messages)
        out = Completion(item.get("text", ""), "mock", self.model, calls, max(1, size // 4), 1)
        self.meter.success(out)
        return out


class FallbackProvider:
    """Try providers in order; move on only for errors another provider can fix."""

    def __init__(self, providers: Sequence[Any]):
        if not providers:
            raise ProviderUnavailable("no provider configured")
        self.providers = list(providers)
        self.name = self.providers[0].name
        self.model = self.providers[0].model

    def describe(self) -> dict[str, Any]:
        return {**self.providers[0].describe(), "fallbacks": [p.describe() for p in self.providers[1:]]}

    def health(self) -> dict[str, Any]:
        checks = [p.health() for p in self.providers]
        return {**checks[0], "ok": any(c["ok"] for c in checks), "fallbacks": checks[1:]}

    def chat(self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]] | None = None) -> Completion:
        failed: list[str] = []
        for index, provider in enumerate(self.providers):
            try:
                completion = provider.chat(messages, tools)
            except FALLBACK_ON as exc:
                failed.append(f"{provider.name}/{provider.model}: {exc.kind}")
                if index == len(self.providers) - 1:
                    raise
                continue
            completion.fallback_from = failed
            return completion
        raise ProviderUnavailable("no provider answered")  # pragma: no cover


# ================================ Factory ===================================


def build(
    name: str,
    model: str = "",
    base_url: str = "",
    temperature: float = 0.0,
    max_tokens: int = 1024,
    timeout_s: float = 60.0,
    transport: httpx.BaseTransport | None = None,
) -> Any:
    import os

    if name == "mock":
        return MockProvider(model=model or "mock-1")
    if name not in PROVIDERS:
        raise ProviderUnavailable(f"unknown provider {name!r}; supported: {PROVIDERS}", name)
    env = KEY_ENV.get(name)
    key = (os.environ.get(env) or "").strip() if env else None
    if env and not key:
        raise ProviderUnavailable(f"{env} is not set in the environment or .env", name)
    return ChatProvider(
        name,
        model or DEFAULT_MODELS[name],
        base_url or None,
        key,
        temperature,
        max_tokens,
        timeout_s,
        transport=transport,
    )


def from_settings(settings: Any, transport: httpx.BaseTransport | None = None) -> Any:
    """The configured provider, wrapped in a fallback chain when a fallback is set.

    A fallback that cannot be built (e.g. no key) is skipped; a primary that cannot be
    built is skipped too when a fallback exists, so Ollama alone still works.
    """
    common = dict(
        temperature=settings.llm_temperature,
        max_tokens=settings.llm_max_tokens,
        timeout_s=settings.llm_timeout_s,
        transport=transport,
    )

    def url(name: str) -> str:
        return settings.ollama_base_url if name == "ollama" else ""

    chain: list[Any] = []
    errors: list[str] = []
    specs = [(settings.llm_provider, settings.llm_model)]
    # comma-separated, tried in order: e.g. "groq,ollama" with "openai/gpt-oss-20b,gemma4:e2b"
    names = [n.strip() for n in settings.llm_fallback_provider.split(",") if n.strip()]
    models = [m.strip() for m in settings.llm_fallback_model.split(",")]
    specs += [(name, models[i] if i < len(models) else "") for i, name in enumerate(names)]
    if getattr(settings, "local_only", False):
        # privacy mode: only the local model, whatever the chain says
        specs = [(n, m) for n, m in specs if n == "ollama"] or [("ollama", DEFAULT_MODELS["ollama"])]
    for name, model in specs:
        try:
            chain.append(build(name, model, url(name), **common))
        except ProviderUnavailable as exc:
            errors.append(str(exc))
    if not chain:
        raise ProviderUnavailable("; ".join(errors))
    return chain[0] if len(chain) == 1 else FallbackProvider(chain)
