from types import SimpleNamespace
from typing import Any

import pytest

from jarvis import notices, routines
from jarvis.llm.providers import MockProvider, UsageMeter
from jarvis.orchestrator.agent_loop import Agent
from jarvis.orchestrator.fast_path import FastPath
from jarvis.routines import Routine, RoutineManager, RoutineStore, clean_name, schtasks_args
from jarvis.tools.base import RiskTier, Tool, ToolError, ToolResult
from jarvis.tools.registry import ToolRegistry


class Act(Tool):
    """A reversible action that records its calls."""

    parameters = {"type": "object", "properties": {"x": {"type": "integer"}}, "required": []}
    risk = RiskTier.REVERSIBLE

    def __init__(self, name, risk=RiskTier.REVERSIBLE, log=None):
        self.name, self.risk, self.log = name, risk, log if log is not None else []
        self.description = name

    def describe_call(self, args):
        return f"{self.name} {args}"

    def run(self, args: dict[str, Any]) -> ToolResult:
        self.log.append((self.name, args))
        return ToolResult(True, f"{self.name} done")


def setup(tmp_path, confirm=True):
    log: list = []
    tools = [
        Act("open_app", log=log),
        Act("volume", log=log),
        Act("lookup", RiskTier.READ, log),
        Act("delete_path", RiskTier.DESTRUCTIVE, log),
        Act("format_disk", RiskTier.SYSTEM, log),
    ]
    manager = RoutineManager(RoutineStore(tmp_path / "routines.json"))
    registry = ToolRegistry(tools)
    for tool in routines.build(manager):
        registry.register(tool)
    asked: list[str] = []
    agent = Agent(MockProvider([], meter=UsageMeter()), registry, confirmer=lambda d, t: asked.append(d) or confirm)
    manager.bind(agent)
    return agent, manager, log, asked


def step(tool, **args):
    return {"tool": tool, "args": args}


@pytest.mark.parametrize("raw, name", [("Work Mode", "work mode"), ("focus  routine", "focus"), ("gym-1", "gym-1")])
def test_clean_name(raw, name):
    assert clean_name(raw) == name


@pytest.mark.parametrize("bad", ['work" & calc', "", "a" * 41, "../x", "x;y"])
def test_clean_name_rejects_unsafe(bad):
    with pytest.raises(ToolError):
        clean_name(bad)


def test_save_run_and_persist(tmp_path):
    agent, manager, log, asked = setup(tmp_path)
    out, outcome = agent.execute(
        "save_routine", {"name": "Work Mode", "steps": [step("open_app", x=1), step("volume", x=30)]}
    )
    assert outcome["ok"], out
    out, outcome = agent.execute("run_routine", {"name": "work"})
    assert outcome["ok"] and "2 of 2" in out
    assert log == [("open_app", {"x": 1}), ("volume", {"x": 30})] and asked == []
    assert RoutineStore(tmp_path / "routines.json").find("work mode").steps[1]["args"] == {"x": 30}


def test_string_args_are_repaired_when_saved(tmp_path):
    agent, manager, _, _ = setup(tmp_path)
    agent.execute("save_routine", {"name": "w", "steps": [{"tool": "volume", "arguments": {"x": "30"}}]})
    assert manager.store.find("w").steps == [{"tool": "volume", "args": {"x": 30}}]


@pytest.mark.parametrize(
    "steps, problem",
    [
        ([step("format_disk")], "never allowed"),
        ([step("run_routine", name="x")], "routine tools"),
        ([step("nope")], "no tool"),
        ([step("volume", x="loud")], "must be integer"),
        ([], "at least one"),
    ],
)
def test_bad_routines_are_refused(tmp_path, steps, problem):
    agent, manager, _, _ = setup(tmp_path)
    out, outcome = agent.execute("save_routine", {"name": "bad", "steps": steps})
    assert not outcome["ok"] and problem in out and manager.store.find("bad") is None


def test_risky_steps_confirmed_once_as_plan(tmp_path):
    agent, manager, log, asked = setup(tmp_path)
    manager.store.put(Routine("clean", [step("delete_path", x=1), step("delete_path", x=2), step("volume", x=5)]))
    agent.execute("run_routine", {"name": "clean"})
    assert len(asked) == 1 and asked[0].startswith("Routine clean")
    assert [name for name, _ in log] == ["delete_path", "delete_path", "volume"]


def test_declined_plan_skips_risky_steps_only(tmp_path):
    agent, manager, log, asked = setup(tmp_path, confirm=False)
    manager.store.put(Routine("clean", [step("delete_path", x=1), step("delete_path", x=2), step("volume", x=5)]))
    out, _ = agent.execute("run_routine", {"name": "clean"})
    assert log == [("volume", {"x": 5})] and "1 of 3" in out


def test_record_by_demonstration(tmp_path):
    agent, manager, log, _ = setup(tmp_path)
    agent.execute("start_recording", {"name": "evening"})
    agent.execute("open_app", {"x": 1})
    agent.execute("lookup", {})  # read-only: not part of the routine
    agent.execute("volume", {"x": 20})
    out, outcome = agent.execute("stop_recording", {})
    assert outcome["ok"] and "2 steps" in out
    r = manager.store.find("evening")
    assert r.source == "recorded" and [s["tool"] for s in r.steps] == ["open_app", "volume"]
    assert manager.recording is None


def test_stop_without_recording_fails(tmp_path):
    agent, _, _, _ = setup(tmp_path)
    out, outcome = agent.execute("stop_recording", {})
    assert not outcome["ok"] and "not recording" in out


def test_save_is_undoable(tmp_path):
    agent, manager, _, _ = setup(tmp_path)
    tool = agent.registry.get("save_routine")
    res = tool.run({"name": "w", "steps": [step("volume", x=1)]})
    tool.undo(res.undo)
    assert manager.store.find("w") is None


@pytest.mark.parametrize(
    "when, tail",
    [
        ("daily 9:05", ["/SC", "DAILY", "/ST", "09:05"]),
        ("weekdays 08:30", ["/SC", "WEEKLY", "/D", "MON,TUE,WED,THU,FRI", "/ST", "08:30"]),
        ("weekly sat 10:00", ["/SC", "WEEKLY", "/D", "SAT", "/ST", "10:00"]),
        ("logon", ["/SC", "ONLOGON"]),
    ],
)
def test_schtasks_args(when, tail):
    args = schtasks_args("work mode", when, "cmd")
    assert args[:6] == ["schtasks", "/Create", "/F", "/TN", "Jarvis\\work mode", "/TR"] and args[7:] == tail


@pytest.mark.parametrize("bad", ["every hour", "daily 25:00", "daily 9", "monthly 1 09:00"])
def test_schtasks_args_rejects(bad):
    with pytest.raises(ToolError):
        schtasks_args("w", bad, "cmd")


def test_schedule_only_unattended_safe_routines(tmp_path):
    agent, manager, _, asked = setup(tmp_path)
    calls: list[list[str]] = []
    schedule = routines.ScheduleRoutine(manager, runner=calls.append)
    manager.store.put(Routine("safe", [step("volume", x=5)]))
    manager.store.put(Routine("risky", [step("delete_path", x=1)]))
    assert schedule.run({"name": "safe", "when": "daily 09:00"}).ok
    assert manager.store.find("safe").schedule == "daily 09:00" and calls[0][4] == "Jarvis\\safe"
    assert '--routine "safe"' in calls[0][6]
    with pytest.raises(ToolError, match="unattended"):
        schedule.run({"name": "risky", "when": "daily 09:00"})
    assert schedule.risk == RiskTier.DESTRUCTIVE  # creating a schedule is always confirmed


def test_fast_path_runs_saved_routines():
    names = {"work mode", "gaming"}
    fast = FastPath(routine_resolver=lambda s: s if s in names else (s + " mode" if s + " mode" in names else None))
    assert fast.match("start work mode").args == {"name": "work mode"}
    assert fast.match("work mode").tool == "run_routine"
    assert fast.match("run the gaming routine").args == {"name": "gaming"}
    assert fast.match("start work").args == {"name": "work mode"}
    assert fast.match("start notepad") is None or fast.match("start notepad").tool != "run_routine"


def test_headless_routine_run_declines_risky_steps(tmp_path, monkeypatch, capsys):
    from jarvis import cli
    from jarvis.config import Settings
    from jarvis.tools.devices import Volume
    from jarvis.tools.files import DeletePath

    settings = Settings(data_dir=tmp_path)
    steps = [step("volume", action="mute"), step("delete_path", path=str(tmp_path / "x.txt"))]
    RoutineStore(tmp_path / "routines.json").put(Routine("quiet", steps))
    ran = []
    monkeypatch.setattr(Volume, "run", lambda self, args: ran.append(args) or ToolResult(True, "Muted."))
    monkeypatch.setattr(Volume, "verify", lambda self, args, result: None)
    monkeypatch.setattr(DeletePath, "run", lambda self, args: ran.append(args) or ToolResult(True, "deleted"))
    assert cli.run_routine_headless(settings, "quiet") == 0  # partly done counts as ran
    assert ran == [{"action": "mute"}]  # nobody to confirm the delete, so it was declined
    assert "1 of 2" in capsys.readouterr().out
    assert cli.run_routine_headless(settings, "missing") == 1


# ------------------------------------------------------------------ notices


def battery(percent, plugged):
    return SimpleNamespace(percent=percent, power_plugged=plugged)


def test_battery_warns_once_until_recharged():
    readings = iter([battery(50, False), battery(19, False), battery(15, False), battery(30, True), battery(18, False)])
    check = notices.BatteryCheck(20, read=lambda: next(readings))
    results = [check() for _ in range(5)]
    assert results[0] is None and "19 percent" in results[1] and results[2] is None
    assert results[3] is None and "18 percent" in results[4]


def test_notifier_is_opt_in_and_survives_broken_checks():
    assert notices.build("", print) is None
    said: list[str] = []

    def boom():
        raise RuntimeError("sensor")

    n = notices.Notifier([boom, lambda: "hello"], said.append)
    assert n.tick() == ["hello"] and said == ["hello"]


def test_routine_steps_appear_in_the_turn(tmp_path):
    from jarvis.orchestrator.session import Session

    agent, manager, _, _ = setup(tmp_path)
    manager.store.put(Routine("work mode", [step("open_app", x=1), step("volume", x=2)]))
    fast = FastPath(routine_resolver=lambda s: "work mode" if "work" in s else None)
    result = Session(agent, fast).handle("start work mode")
    assert [c["tool"] for c in result.tool_calls] == ["run_routine", "open_app", "volume"]
    assert result.tool_calls[1]["nested"] and agent.drain_nested() == []


def test_recording_commands_use_the_fast_path():
    fast = FastPath(routine_resolver=lambda s: None)
    assert fast.match("start recording a routine called evening").args == {"name": "evening"}
    assert fast.match("begin recording study mode").args == {"name": "study mode"}
    assert fast.match("stop recording").tool == "stop_recording"
    assert fast.match("done recording").tool == "stop_recording"
    assert fast.match("start recording") is None


def test_steps_sent_as_json_string_are_parsed(tmp_path):
    agent, manager, _, _ = setup(tmp_path)
    steps = '[{"tool": "volume", "args": {"x": 3}}]'
    out, outcome = agent.execute("save_routine", {"name": "w", "steps": steps})
    assert outcome["ok"], out
    assert manager.store.find("w").steps == [{"tool": "volume", "args": {"x": 3}}]


class FakeRunKey:
    def __init__(self):
        self.values = {}

    def set(self, name, command):
        self.values[name] = command

    def get(self, name):
        return self.values.get(name)

    def delete(self, name):
        return self.values.pop(name, None) is not None


def test_logon_schedule_uses_run_key_not_task_scheduler(tmp_path):
    agent, manager, _, _ = setup(tmp_path)
    calls, reg = [], FakeRunKey()
    schedule = routines.ScheduleRoutine(manager, runner=calls.append, reg=reg)
    manager.store.put(Routine("hello", [step("volume", x=5)]))
    assert schedule.run({"name": "hello", "when": "at login"}).ok
    assert '--routine "hello"' in reg.values["Jarvis routine hello"]
    assert all(c[1] == "/Delete" for c in calls)  # no Task Scheduler task created
    schedule.run({"name": "hello", "when": "daily 07:00"})
    assert "Jarvis routine hello" not in reg.values and calls[-1][1] == "/Create"
    routines.unschedule("hello", calls.append, reg)
    assert calls[-1][1] == "/Delete"


def test_startup_toggle_uses_its_own_value():
    from jarvis import startup

    reg = FakeRunKey()
    reg.values["OneDrive"] = "keep me"
    assert "off" in startup.status(reg)
    startup.enable(reg, app=False)
    assert reg.values["Jarvis"].endswith("--voice") and "off" not in startup.status(reg)
    startup.enable(reg, app=True)
    assert reg.values["Jarvis"].endswith("--app --hidden")
    startup.disable(reg)
    assert reg.values == {"OneDrive": "keep me"}


def test_wifi_schedule_uses_a_network_event_trigger(tmp_path):
    agent, manager, _, _ = setup(tmp_path)
    calls, reg = [], FakeRunKey()
    schedule = routines.ScheduleRoutine(manager, runner=calls.append, reg=reg)
    manager.store.put(Routine("office", [step("volume", x=5)]))
    result = schedule.run({"name": "office", "when": "Wi-Fi  Office Net"})
    assert result.ok and manager.store.find("office").schedule == "wifi Office Net"  # the name keeps its case
    create = calls[-1]
    assert create[create.index("/SC") + 1] == "ONEVENT"
    assert create[create.index("/EC") + 1] == "Microsoft-Windows-NetworkProfile/Operational"
    query = create[create.index("/MO") + 1]
    assert "EventID=10000" in query and "'Office Net'" in query


@pytest.mark.parametrize("bad", ["wifi Bob's net", 'wifi x"]', "wifi " + "a" * 40, "wifi "])
def test_wifi_names_that_could_break_the_query_are_refused(bad):
    with pytest.raises(ToolError):
        routines.normalise_when(bad)
