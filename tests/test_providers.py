import json

import httpx
import pytest

from jarvis.llm.providers import (
    ChatProvider,
    FallbackProvider,
    MalformedResponse,
    MockProvider,
    ProviderUnavailable,
    QuotaExhausted,
    RateLimited,
    UsageMeter,
)


def provider(handler, **kw):
    return ChatProvider(
        "groq", "m", api_key="k", transport=httpx.MockTransport(handler), sleep=lambda s: None, meter=UsageMeter(), **kw
    )


def ok_body(message, usage=None):
    return {"model": "m", "choices": [{"message": message, "finish_reason": "stop"}], "usage": usage or {}}


def test_parses_text_and_tool_calls():
    def handler(request):
        body = json.loads(request.content)
        assert body["tools"][0]["function"]["name"] == "get_time"
        assert body["tool_choice"] == "auto"
        call = {"id": "c1", "type": "function", "function": {"name": "get_time", "arguments": "{}"}}
        return httpx.Response(200, json=ok_body({"content": None, "tool_calls": [call]}, {"prompt_tokens": 7}))

    tool = {"type": "function", "function": {"name": "get_time", "parameters": {}}}
    out = provider(handler).chat([{"role": "user", "content": "time?"}], [tool])
    assert out.text == ""
    assert out.tool_calls[0].name == "get_time" and out.tool_calls[0].arguments == {}
    assert out.input_tokens == 7
    msg = out.assistant_message()
    assert msg["tool_calls"][0]["function"]["name"] == "get_time"


def test_bad_tool_arguments_are_malformed():
    call = {"id": "c1", "function": {"name": "x", "arguments": "{not json"}}
    p = provider(lambda r: httpx.Response(200, json=ok_body({"content": "", "tool_calls": [call]})))
    with pytest.raises(MalformedResponse):
        p.chat([{"role": "user", "content": "hi"}])


def test_groq_tool_use_failed_is_malformed():
    p = provider(lambda r: httpx.Response(400, json={"error": {"code": "tool_use_failed"}}))
    with pytest.raises(MalformedResponse):
        p.chat([{"role": "user", "content": "hi"}])


def test_rate_limit_waits_then_succeeds():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"retry-after": "1"}, text="rate limit")
        return httpx.Response(200, json=ok_body({"content": "hi"}))

    assert provider(handler).chat([{"role": "user", "content": "x"}]).text == "hi"
    assert calls["n"] == 2


def test_daily_quota_not_retried():
    p = provider(lambda r: httpx.Response(429, text="Limit tokens per day (TPD) reached"))
    with pytest.raises(QuotaExhausted):
        p.chat([{"role": "user", "content": "x"}])


def test_rate_limit_gives_up_past_cap():
    p = provider(lambda r: httpx.Response(429, headers={"retry-after": "100"}, text="slow down"))
    with pytest.raises(RateLimited):
        p.chat([{"role": "user", "content": "x"}])


def test_fallback_moves_on_and_records():
    bad = provider(lambda r: httpx.Response(401, text="no"))
    good = MockProvider(["fine"], meter=UsageMeter())
    out = FallbackProvider([bad, good]).chat([{"role": "user", "content": "x"}])
    assert out.text == "fine"
    assert out.fallback_from == ["groq/m: unavailable"]


def test_fallback_last_error_propagates():
    bad = provider(lambda r: httpx.Response(401, text="no"))
    with pytest.raises(ProviderUnavailable):
        FallbackProvider([bad]).chat([{"role": "user", "content": "x"}])
