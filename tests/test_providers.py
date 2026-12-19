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


def _text_completion(text):
    from jarvis.llm.providers import Completion

    return Completion(text=text, provider="p", model="m")


def test_recovers_qwen_xml_tool_call_written_as_text():
    from jarvis.llm.providers import recover_text_calls

    text = "<tool_call>\n<function=browser_click>\n<parameter=target>\nOpening hours\n</parameter>\n"
    text += "</function>\n</tool_call>"
    c = recover_text_calls(_text_completion(text), {"browser_click"})
    assert c.text == "" and [(t.name, t.arguments) for t in c.tool_calls] == [
        ("browser_click", {"target": "Opening hours"})
    ]


def test_recovers_json_tool_call_written_as_text():
    from jarvis.llm.providers import recover_text_calls

    c = recover_text_calls(_text_completion('{"name": "browser_read", "parameters": {}}'), {"browser_read"})
    assert [(t.name, t.arguments) for t in c.tool_calls] == [("browser_read", {})]


def test_text_recovery_leaves_answers_and_unoffered_tools_alone():
    from jarvis.llm.providers import recover_text_calls

    answer = recover_text_calls(_text_completion("The shop opens at 9."), {"browser_read"})
    assert answer.tool_calls == [] and answer.text == "The shop opens at 9."
    unknown = recover_text_calls(_text_completion('{"name": "delete_everything", "arguments": {}}'), {"browser_read"})
    assert unknown.tool_calls == []
    mixed = "Sure! <function=browser_read></function>"
    assert recover_text_calls(_text_completion(mixed), {"browser_read"}).tool_calls == []
