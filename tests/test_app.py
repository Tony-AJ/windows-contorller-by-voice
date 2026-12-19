"""The desktop app's engine, single-instance handshake, shortcuts and page safety - without opening a window."""

import json
import re
import socket
import threading
import time
from types import SimpleNamespace

import pytest

from jarvis.app import core as app_core
from jarvis.app.core import SOURCE, AppCore, Dispatch, Prompts, model_label
from jarvis.config import Settings
from jarvis.tools.base import RiskTier


def settings(tmp_path, **kw):
    return Settings(data_dir=tmp_path, **kw)


def wait_for(predicate, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return False


# ---- prompts and dispatch -------------------------------------------------------------------------------------


def test_prompt_waits_for_the_window_answer():
    events = []
    prompts = Prompts(events.append)
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("v", prompts.ask("confirm", text="delete x")))
    t.start()
    assert wait_for(lambda: any(e["type"] == "prompt" for e in events))
    pid = next(e["id"] for e in events if e["type"] == "prompt")
    assert prompts.answer(pid, "yes")
    t.join(2)
    assert out["v"] == "yes" and events[-1] == {"type": "prompt_done", "id": pid}
    assert not prompts.answer(pid, "yes")  # answered once only


def test_unanswered_prompt_times_out_as_no_answer():
    assert Prompts(lambda e: None).ask("confirm", timeout=0.05) is None


def test_password_answers_are_never_logged():
    seen = []
    prompts = Prompts(lambda e: None)
    prompts.on_answer = lambda kind, value: seen.append((kind, value))
    t = threading.Thread(target=lambda: prompts.ask("password", timeout=2))
    t.start()
    assert wait_for(lambda: prompts.open_ids())
    prompts.answer(prompts.open_ids()[0], "blue-Kettle-42")
    t.join(2)
    assert seen == [("password", "(hidden)")]


def test_dispatch_routes_by_where_the_request_came_from():
    asked = []
    d = Dispatch(lambda desc, tier: asked.append("ui") or True, None)
    d.voice_confirm = lambda desc, tier: asked.append("voice") or False
    SOURCE.kind = "typed"
    assert d.confirm("x", RiskTier.DESTRUCTIVE)
    SOURCE.kind = "voice"
    assert not d.confirm("x", RiskTier.DESTRUCTIVE)
    d.voice_confirm = None
    assert not d.confirm("x", RiskTier.DESTRUCTIVE)  # a spoken request with no voice to answer: refused
    SOURCE.kind = "typed"
    assert asked == ["ui", "voice"]
    assert not d.admin("restart")  # no admin approver for typed requests here: refused
    assert d.last_reason


# ---- the core -----------------------------------------------------------------------------------------------


class FakeSession:
    def __init__(self, core_ref):
        self.core_ref = core_ref

    def handle(self, text):
        ok = self.core_ref["core"].dispatch.confirm("delete notes.txt", RiskTier.DESTRUCTIVE)
        calls = [{"tool": "delete_path", "ok": ok, "decision": "allow" if ok else "declined"}]
        return SimpleNamespace(answer="Deleted." if ok else "Left it.", tool_calls=calls)


def make_core(tmp_path, factory=None):
    events, ref = [], {}
    core = AppCore(
        settings(tmp_path), events.append, voice=False, session_factory=factory or (lambda: FakeSession(ref))
    )
    ref["core"] = core
    core.start()
    assert wait_for(lambda: core.session is not None or core.state == "offline")
    return core, events


def test_typed_turn_asks_in_the_window_and_reports(tmp_path):
    core, events = make_core(tmp_path)
    assert core.send("delete notes.txt")
    assert wait_for(lambda: any(e["type"] == "prompt" for e in events))
    prompt = next(e for e in events if e["type"] == "prompt")
    assert prompt["kind"] == "confirm" and "notes.txt" in prompt["text"]
    core.answer(prompt["id"], "no")
    assert wait_for(lambda: any(e["type"] == "message" and e["role"] == "jarvis" for e in events))
    reply = [e for e in events if e["type"] == "message"][-1]
    assert reply["text"] == "Left it." and reply["actions"][0]["ok"] is False
    assert [m["role"] for m in core.snapshot()["messages"]] == ["user", "jarvis"]
    assert core.state == "idle"


def test_start_failure_shows_offline(tmp_path):
    def broken():
        raise RuntimeError("GROQ_API_KEY missing")

    core, events = make_core(tmp_path, broken)
    assert core.state == "offline"
    assert any(e["type"] == "error" and "GROQ_API_KEY" in e["text"] for e in events)
    assert not core.send("hello")


def test_voice_turns_are_marked_spoken(tmp_path):
    core, events = make_core(tmp_path)
    handle = core._wrap_voice(lambda text: SimpleNamespace(answer="Done.", tool_calls=[]))
    handle("open notepad")
    roles = [(e["role"], e["via"]) for e in events if e["type"] == "message"]
    assert roles == [("user", "voice"), ("jarvis", "voice")]
    SOURCE.kind = "typed"


def test_snapshot_reports_admin_setup(tmp_path):
    (tmp_path / "voice").mkdir()
    (tmp_path / "voice" / "voiceprint.npz").write_bytes(b"x")
    core, _ = make_core(tmp_path)
    snap = core.snapshot()
    assert snap["voiceprint"] and not snap["password"] and snap["state"] == "idle"
    json.dumps(snap)  # must cross into the page


def test_model_label(tmp_path):
    assert (
        model_label(settings(tmp_path, llm_provider="groq", llm_model="openai/gpt-oss-120b")) == "gpt-oss-120b (Groq)"
    )
    assert "local" in model_label(settings(tmp_path, local_only=True))


def test_admin_lines_from_voice_reach_the_window(tmp_path):
    core, events = make_core(tmp_path)
    core.log('  admin: Say: "Jarvis, verify me: one two"')
    assert events[-1] == {"type": "note", "text": 'Say: "Jarvis, verify me: one two"'}
    assert "admin:" in (tmp_path / "app.log").read_text("utf-8")


# ---- single instance, shortcuts, page -----------------------------------------------------------------------


def test_second_launch_shows_the_running_window_only_with_its_token(tmp_path):
    from jarvis.app.window import SingleInstance

    shown = []
    first = SingleInstance(tmp_path)
    first.listen(lambda: shown.append(1))
    info = json.loads((tmp_path / "app.port").read_text("utf-8"))
    with socket.create_connection(("127.0.0.1", info["port"])) as conn:
        conn.sendall(b"wrong-token show\n")
    assert SingleInstance(tmp_path).ask_running_to_show()
    assert wait_for(lambda: shown == [1])
    first.release()
    assert not (tmp_path / "app.port").exists()


def test_shortcuts_point_at_the_windowless_app(monkeypatch, tmp_path):
    from jarvis.app import shortcuts

    monkeypatch.setattr(shortcuts, "places", lambda: [tmp_path / "Jarvis.lnk"])
    seen = {}

    def fake_run(argv, env, **kw):
        seen.update(env)
        return SimpleNamespace(returncode=0)

    assert shortcuts.create(run=fake_run) == [tmp_path / "Jarvis.lnk"]
    assert seen["JARVIS_EXE"].lower().endswith(("jarvisw.exe", "jarvis.exe", "pythonw.exe", "python.exe"))
    assert seen["JARVIS_ICON"].endswith("jarvis.ico")


PAGE = (app_core.Path(app_core.__file__).with_name("ui.html")).read_text("utf-8")


def test_page_loads_nothing_from_the_internet():
    assert not re.search(r"(src|href)\s*=\s*[\"']https?:", PAGE)
    assert "default-src 'none'" in PAGE


def test_page_never_focuses_yes_and_waits_before_answers_count():
    assert "armed" in PAGE and "setTimeout(() => { armed = true" in PAGE
    assert '.btn.go").focus' not in PAGE and "first.focus" not in PAGE
    assert "if (!value || !armed) return" in PAGE  # a stray Enter is not a wrong password


@pytest.fixture(autouse=True)
def reset_source():
    yield
    SOURCE.kind = "typed"
