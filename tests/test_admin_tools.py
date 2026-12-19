"""Admin actions: the agent runs them only after the owner's check; commands are fixed templates."""

import json
import subprocess
from typing import Any

import pytest

from jarvis.llm.providers import MockProvider, UsageMeter
from jarvis.orchestrator.agent_loop import Agent, Limits
from jarvis.orchestrator.audit import AuditLog
from jarvis.security.admin_gate import AdminApprover, GateResult
from jarvis.tools import admin
from jarvis.tools.base import ToolError, ToolResult
from jarvis.tools.registry import ToolRegistry, default_registry


class Recorder:
    """Stands in for subprocess and UAC: records every command, answers from a script."""

    def __init__(self, stdout="", code=0):
        self.calls: list[list[str]] = []
        self.elevated: list[tuple[str, list[str]]] = []
        self.stdout, self.code = stdout, code

    def run(self, argv, timeout=60, env=None):
        self.calls.append(argv)
        return subprocess.CompletedProcess(argv, self.code, self.stdout, "")

    def elevate(self, exe, args, timeout=300):
        self.elevated.append((exe, args))
        return self.code


@pytest.fixture
def fake(monkeypatch):
    rec = Recorder()
    monkeypatch.setattr(admin, "_run", rec.run)
    monkeypatch.setattr(admin, "run_elevated", rec.elevate)
    return rec


def call(name, **arguments):
    return {"tool_calls": [{"name": name, "arguments": arguments}]}


class FakeShutdown(admin.AdminTool):
    name = "shutdown_pc"
    description = "fake"
    parameters = {"type": "object", "properties": {"action": {"type": "string"}}, "required": ["action"]}

    def __init__(self):
        self.runs = 0

    def run(self, args: dict[str, Any]) -> ToolResult:
        self.runs += 1
        return ToolResult(True, "scheduled")


def agent_with(tool, approver, tmp_path=None):
    return Agent(
        MockProvider([call(tool.name, action="restart"), "done"], meter=UsageMeter()),
        ToolRegistry([tool]),
        confirmer=lambda d, t: True,
        limits=Limits(max_steps=4),
        admin_approver=approver,
        audit=AuditLog(tmp_path / "audit.jsonl") if tmp_path else None,
    )


# ---- the agent's gate ----------------------------------------------------------------------------------------


def test_admin_tool_denied_without_approver():
    tool = FakeShutdown()
    agent_with(tool, None).run("restart")
    assert tool.runs == 0


def test_admin_tool_runs_when_owner_approves(tmp_path):
    tool, asked = FakeShutdown(), []
    agent_with(tool, lambda d: asked.append(d) or True, tmp_path).run("restart")
    assert tool.runs == 1 and asked
    events = [json.loads(line) for line in (tmp_path / "audit.jsonl").read_text("utf-8").splitlines()]
    assert any(e.get("event") == "admin_gate" and e.get("approved") for e in events)


def test_admin_tool_refused_when_check_fails():
    tool = FakeShutdown()
    agent_with(tool, lambda d: False).run("restart")
    assert tool.runs == 0


def test_broken_check_refuses():
    tool = FakeShutdown()

    def broken(_):
        raise RuntimeError("mic unplugged")

    agent_with(tool, broken).run("restart")
    assert tool.runs == 0


def test_plain_system_tools_stay_denied_even_with_approver():
    from jarvis.tools.powershell import TOOLS

    ps = next(t for t in TOOLS if t.name == "run_powershell")
    asked = []
    a = Agent(
        MockProvider([call("run_powershell", command="Stop-Computer"), "done"], meter=UsageMeter()),
        ToolRegistry([ps]),
        confirmer=lambda d, t: True,
        admin_approver=lambda d: asked.append(d) or True,
    )
    a.run("shut down")
    assert asked == []


def test_approver_needs_yes_before_the_gate():
    class Gate:
        checked = 0

        def verify(self):
            Gate.checked += 1
            return GateResult(True, "voice", "ok")

    assert not AdminApprover(Gate(), confirm=lambda d: False, out=lambda *_: None)("restart")
    assert Gate.checked == 0
    assert AdminApprover(Gate(), confirm=lambda d: True, out=lambda *_: None)("restart")


def test_registry_marks_every_changing_admin_tool():
    reg = default_registry()
    for name in ("shutdown_pc", "install_app", "uninstall_app", "set_service", "set_firewall"):
        assert getattr(reg.get(name), "admin", False), name
    for name in ("find_package", "service_status", "firewall_status"):
        assert not getattr(reg.get(name), "admin", False), name


# ---- the tools ---------------------------------------------------------------------------------------------


def test_shutdown_uses_delay_and_can_be_cancelled(fake):
    tool = admin.PowerOff()
    result = tool.run({"action": "restart", "delay_s": 120})
    assert fake.calls[0][:4] == ["shutdown", "/r", "/t", "120"]
    assert tool.undo(result.undo).ok and fake.calls[-1] == ["shutdown", "/a"]


@pytest.mark.parametrize("bad", ["VLC & calc", "a", "--force", "Mozilla.Firefox;rm", "../x", ""])
def test_install_rejects_odd_package_ids(fake, bad):
    with pytest.raises(ToolError):
        admin.InstallApp().run({"package_id": bad})
    assert fake.calls == []


def test_install_runs_exact_winget_id(fake):
    admin.InstallApp().run({"package_id": "VideoLAN.VLC"})
    install = fake.calls[-1]
    assert install[:4] == ["winget", "install", "--id", "VideoLAN.VLC"] and "--exact" in install


def test_install_unknown_package(fake):
    fake.code = 1
    with pytest.raises(ToolError, match="no package"):
        admin.InstallApp().run({"package_id": "No.Such.App"})


def test_service_stop_elevates_with_resolved_name(fake, monkeypatch):
    monkeypatch.setattr(
        admin,
        "find_services",
        lambda n: [{"Name": "Spooler", "DisplayName": "Print Spooler", "Status": "Running", "StartType": "Automatic"}],
    )
    result = admin.SetService().run({"name": "print spooler", "action": "stop"})
    assert fake.elevated == [("cmd.exe", ["/c", "net stop Spooler /y"])]
    assert result.undo == {"name": "Spooler", "action": "start"}


def test_protected_service_never_stopped(fake, monkeypatch):
    monkeypatch.setattr(
        admin,
        "find_services",
        lambda n: [{"Name": "WinDefend", "DisplayName": "Defender", "Status": "Running", "StartType": "Automatic"}],
    )
    with pytest.raises(ToolError, match="will not stop"):
        admin.SetService().run({"name": "WinDefend", "action": "stop"})
    assert fake.elevated == []


def test_service_with_odd_name_refused(fake, monkeypatch):
    monkeypatch.setattr(
        admin,
        "find_services",
        lambda n: [{"Name": "x&calc", "DisplayName": "x", "Status": "Stopped", "StartType": "Manual"}],
    )
    with pytest.raises(ToolError):
        admin.SetService().run({"name": "x", "action": "start"})
    assert fake.elevated == []


def test_firewall_off_then_undo_restores(fake, monkeypatch):
    states = iter([{"domain": "on", "private": "on", "public": "on"}])
    monkeypatch.setattr(admin, "firewall_states", lambda: next(states))
    tool = admin.SetFirewall()
    assert "less protected" in tool.describe_call({"state": "off"})
    result = tool.run({"state": "off"})
    assert fake.elevated[0] == ("netsh.exe", ["advfirewall", "set", "allprofiles", "state", "off"])
    assert result.undo == {"previous": {"domain": "on", "private": "on", "public": "on"}}
    tool.undo(result.undo)
    assert ("netsh.exe", ["advfirewall", "set", "publicprofile", "state", "on"]) in fake.elevated


def test_firewall_state_parsing(monkeypatch):
    out = (
        "Domain Profile Settings:\n---\nState    ON\n\n"
        "Private Profile Settings:\nState   OFF\n\nPublic Profile Settings:\nState ON\n"
    )
    monkeypatch.setattr(admin, "_run", lambda *a, **k: subprocess.CompletedProcess(a, 0, out, ""))
    assert admin.firewall_states() == {"domain": "on", "private": "off", "public": "on"}


def test_uac_declined_is_reported(monkeypatch):
    monkeypatch.setattr(admin, "_run", lambda *a, **k: subprocess.CompletedProcess(a, 1223, "", ""))
    with pytest.raises(ToolError, match="declined"):
        admin.run_elevated("netsh.exe", ["advfirewall"])


# ---- memory and logging after a refused admin check ------------------------------------------------------------


def test_refused_admin_turns_are_not_remembered(tmp_path):
    from types import SimpleNamespace

    from jarvis.memory.context import Memory

    memory = Memory.open(tmp_path / "m.sqlite")
    refused = {"tool": "set_service", "arguments": {}, "ok": False, "decision": "denied", "admin": True}
    memory.record_turn("stop the spooler", SimpleNamespace(tool_calls=[refused], answer="Refused.", via="agent"))
    memory.record_turn("restart my laptop", SimpleNamespace(tool_calls=[], answer="I can't without admin approval."))
    assert memory.store.count("episodes") == 0
    memory.record_turn("open notepad", SimpleNamespace(tool_calls=[], answer="Opened Notepad."))
    assert memory.store.count("episodes") == 1


def test_gate_reason_reaches_audit(tmp_path):
    class Gate:
        def verify(self):
            return GateResult(False, "password", "Wrong password.")

    approver = AdminApprover(Gate(), confirm=lambda d: True, out=lambda *_: None)
    agent_with(FakeShutdown(), approver, tmp_path).run("restart")
    events = [json.loads(line) for line in (tmp_path / "audit.jsonl").read_text("utf-8").splitlines()]
    gate = next(e for e in events if e.get("event") == "admin_gate")
    assert gate["why"] == "password: Wrong password."


def test_prompt_tells_model_to_call_admin_tools():
    from jarvis.orchestrator.agent_loop import SYSTEM_PROMPT

    assert "shutdown_pc" in SYSTEM_PROMPT and "never refuse" in SYSTEM_PROMPT


def test_voice_approver_beeps_and_asks_again_when_it_hears_nothing(tmp_path):
    from jarvis.security.admin_gate import voice_approver

    said, beeps, answers = [], [], iter(["", "yes"])
    approver = voice_approver(
        tmp_path,
        speak=said.append,
        listen_text=lambda: next(answers),
        listen_audio=lambda: None,
        log=lambda *_: None,
        cue=lambda: beeps.append(1),
    )
    assert approver.confirm("restart the computer in 60 seconds")
    assert len(beeps) == 2 and any("didn't hear" in s for s in said)


def test_voice_approver_gives_up_after_two_silences(tmp_path):
    from jarvis.security.admin_gate import voice_approver

    approver = voice_approver(
        tmp_path, speak=lambda *_: None, listen_text=lambda: "", listen_audio=lambda: None, log=lambda *_: None
    )
    assert not approver.confirm("restart the computer in 60 seconds")
