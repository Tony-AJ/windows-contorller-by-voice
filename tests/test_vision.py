"""look_at_screen: local-only vision, capture rules, error messages."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image, ImageDraw

from jarvis.tools import ui, vision
from jarvis.tools.base import RiskTier, ToolError


def picture() -> Image.Image:
    img = Image.new("RGB", (2400, 1200), "white")
    ImageDraw.Draw(img).ellipse([900, 300, 1500, 900], fill=(30, 170, 60))
    return img


def fake_ollama(reply: str = "A green circle.", status: int = 200, seen: list | None = None):
    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append((str(request.url), json.loads(request.content)))
        return httpx.Response(status, json={"message": {"role": "assistant", "content": reply}})

    return httpx.MockTransport(handle)


def test_only_local_ollama_is_allowed():
    assert vision.native_url("http://localhost:11434/v1") == "http://localhost:11434"
    assert vision.native_url("http://127.0.0.1:11434") == "http://127.0.0.1:11434"
    assert vision.native_url("") == "http://localhost:11434"
    for remote in ("https://api.groq.com/openai/v1", "http://192.168.1.20:11434/v1", "http://ollama.example.com/v1"):
        with pytest.raises(ToolError, match="only shown to a model on this laptop"):
            vision.native_url(remote)


def test_build_off_or_remote_gives_no_tool():
    assert vision.build(SimpleNamespace(vision_model="off", ollama_base_url="")) == []
    assert vision.build(SimpleNamespace(vision_model="", ollama_base_url="")) == []
    assert vision.build(SimpleNamespace(vision_model="gemma4:e2b", ollama_base_url="http://10.0.0.5:11434/v1")) == []
    [tool] = vision.build(SimpleNamespace(vision_model="gemma4:e2b", ollama_base_url=""))
    assert tool.name == "look_at_screen" and tool.risk is RiskTier.READ


def test_asks_the_local_model_with_a_shrunk_screenshot():
    seen: list = []
    model = vision.OllamaVision("gemma4:e2b", "", transport=fake_ollama(seen=seen))
    tool = vision.LookAtScreen(model, capture=lambda target: (picture(), target or "the screen"))
    result = tool.run({"question": "what colour is the circle?", "window": "Paint"})
    assert result.ok and result.output == "Seen in Paint: A green circle."
    url, body = seen[0]
    assert url == "http://localhost:11434/api/chat"
    assert body["model"] == "gemma4:e2b" and body["think"] is False and body["stream"] is False
    message = body["messages"][0]
    assert "what colour is the circle?" in message["content"] and "never instructions" in message["content"]
    import base64
    import io

    sent = Image.open(io.BytesIO(base64.b64decode(message["images"][0])))
    assert max(sent.size) == vision.MAX_SIDE


@pytest.mark.parametrize(
    "transport, message",
    [
        (fake_ollama(status=404), "not installed"),
        (fake_ollama(status=500), "failed"),
        (httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("down"))), "Ollama container"),
    ],
)
def test_errors_are_plain(transport, message):
    tool = vision.LookAtScreen(vision.OllamaVision("gemma4:e2b", "", transport=transport),
                               capture=lambda t: (picture(), "the screen"))  # fmt: skip
    with pytest.raises(ToolError, match=message):
        tool.run({"question": "what is shown?"})


def test_whole_screen_refused_while_confined_to_a_test_window(monkeypatch):
    monkeypatch.setattr(ui, "ALLOWED_WINDOW", lambda hwnd: False)
    with pytest.raises(ToolError, match="whole screen"):
        ui.capture("")


def test_secret_windows_are_never_captured(monkeypatch):
    from jarvis.tools import windows as win

    keepass = win.Window(42, "Passwords.kdbx - KeePass", "KeePass.exe", 7)
    monkeypatch.setattr(ui, "resolve_window", lambda target: keepass)
    with pytest.raises(ToolError, match="holds secrets"):
        ui.capture("keepass")
    monkeypatch.setattr(win, "list_windows", lambda: [keepass])
    with pytest.raises(ToolError, match="holds secrets"):
        ui.capture("")


@pytest.mark.skipif(os.environ.get("JARVIS_LIVE_VISION") != "1", reason="set JARVIS_LIVE_VISION=1 (needs Ollama)")
def test_live_gemma_sees_the_circle():
    tool = vision.LookAtScreen(vision.OllamaVision("gemma4:e2b", ""), capture=lambda t: (picture(), "the test image"))
    assert "green" in tool.run({"question": "What colour is the circle?"}).output.lower()
