import pytest

from jarvis.llm.providers import MockProvider, UsageMeter
from jarvis.orchestrator.agent_loop import Agent
from jarvis.orchestrator.fast_path import FastPath, normalise
from jarvis.orchestrator.session import Session
from jarvis.tools.base import RiskTier, Tool, ToolResult
from jarvis.tools.registry import ToolRegistry

fp = FastPath(app_resolver=lambda name: name in {"notepad", "spotify", "vs code", "calculator"})


@pytest.mark.parametrize(
    "text, tool, args",
    [
        ("Set the volume to 30.", "volume", {"action": "set", "level": 30}),
        ("volume 45 percent", "volume", {"action": "set", "level": 45}),
        ("Hey Jarvis, set volume to fifty", "volume", {"action": "set", "level": 50}),
        ("volume 70%", "volume", {"action": "set", "level": 70}),
        ("turn the volume up", "volume", {"action": "up"}),
        ("turn it up", "volume", {"action": "up"}),
        ("turn it up a bit", "volume", {"action": "up"}),
        ("which windows are open right now?", "list_windows", {}),
        ("louder", "volume", {"action": "up"}),
        ("turn the volume down a bit", "volume", {"action": "down"}),
        ("mute", "volume", {"action": "mute"}),
        ("Unmute the sound please.", "volume", {"action": "unmute"}),
        ("what's the volume", "volume", {"action": "get"}),
        ("brightness 70 percent", "brightness", {"action": "set", "level": 70}),
        ("set brightness to max", "brightness", {"action": "set", "level": 100}),
        ("dim the screen", "brightness", {"action": "down"}),
        ("pause the music", "media_control", {"action": "play_pause"}),
        ("play", "media_control", {"action": "play_pause"}),
        ("next song", "media_control", {"action": "next"}),
        ("skip", "media_control", {"action": "next"}),
        ("previous track", "media_control", {"action": "previous"}),
        ("lock my computer", "lock_screen", {}),
        ("lock the screen", "lock_screen", {}),
        ("take a screenshot", "screenshot", {}),
        ("what time is it", "get_time", {}),
        ("how much battery do I have left", "system_status", {}),
        ("am I plugged in?", "system_status", {}),
        ("show the desktop", "window_action", {"action": "minimize_all"}),
        ("undo that", "undo_last", {}),
        ("open notepad", "open_app", {"name": "notepad"}),
        ("Jarvis, could you launch Spotify please", "open_app", {"name": "spotify"}),
        ("open bluetooth settings", "open_settings", {"page": "bluetooth"}),
        ("open wi-fi settings", "open_settings", {"page": "wifi"}),
        ("open settings", "open_settings", {"page": "home"}),
        ("open youtube", "open_url", {"url": "https://www.youtube.com"}),
        ("open github.com", "open_url", {"url": "github.com"}),
        ("open my downloads", "open_path", {"path": "downloads"}),
        ("open the documents folder", "open_path", {"path": "documents"}),
        ("close notepad", "close_app", {"name": "notepad"}),
        ("quit spotify", "close_app", {"name": "spotify"}),
    ],
)
def test_fast_path_matches(text, tool, args):
    m = fp.match(text)
    assert m is not None, text
    assert (m.tool, m.args) == (tool, args)


@pytest.mark.parametrize(
    "text",
    [
        "open notepad and set the volume to 30",  # compound
        "set the volume to 30 then lock",  # compound
        "if the battery is low lock the screen",  # conditional
        "open the report I was editing yesterday",  # unknown app: needs the agent
        "close it",  # needs context
        "close everything",  # too broad
        "delete my downloads folder",  # never on the fast path
        "what's the weather like",
        "open frobnicator settings",  # unknown settings page
        "set the volume to 300",  # out of range
        "how are you",
        "",
    ],
)
def test_fast_path_declines(text):
    assert fp.match(text) is None


def test_normalise_strips_wake_words_and_politeness():
    assert normalise("Hey Jarvis, can you please mute.") == "mute"
    assert normalise("Okay Jarvis open notepad for me") == "open notepad"


class Recorder(Tool):
    def __init__(self, name, risk=RiskTier.REVERSIBLE):
        self.name, self.description, self.risk = name, "test", risk
        self.parameters = {"type": "object", "properties": {"action": {"type": "string"}}, "required": []}
        self.calls = []

    def run(self, args):
        self.calls.append(args)
        return ToolResult(True, "Muted.")


def test_session_fast_path_skips_llm_but_keeps_policy():
    vol = Recorder("volume")
    provider = MockProvider(["should not be called"], meter=UsageMeter())
    session = Session(Agent(provider, ToolRegistry([vol])), FastPath())
    r = session.handle("mute")
    assert r.via == "fast" and r.answer == "Muted." and vol.calls == [{"action": "mute"}]
    assert provider.calls == 0


def test_session_fast_path_respects_confirmation():
    lock = Recorder("lock_screen", RiskTier.DESTRUCTIVE)  # pretend it were risky
    session = Session(
        Agent(MockProvider(meter=UsageMeter()), ToolRegistry([lock]), confirmer=lambda d, t: False), FastPath()
    )
    r = session.handle("lock my computer")
    assert lock.calls == [] and r.answer == "Okay, I won't."


def test_session_falls_back_to_agent():
    provider = MockProvider(["Hello there."], meter=UsageMeter())
    session = Session(Agent(provider, ToolRegistry([])), FastPath())
    r = session.handle("how are you?")
    assert r.via == "agent" and r.answer == "Hello there." and provider.calls == 1
    assert session.history[-1] == {"role": "assistant", "content": "Hello there."}
