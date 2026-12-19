"""Named routines ("work mode"): saved tool-call sequences, recorded by demonstration, run on demand or on schedule.

Safety (docs/adr/0010):
- Every step runs through Agent.execute: same policy gate, confirmations, audit log and undo journal as any request.
- SYSTEM-tier steps cannot be saved. Routine tools cannot be steps (no recursion).
- Two or more steps that need confirmation are confirmed once, as a plan.
- Scheduled routines run with no one to confirm, so they may only contain steps that need no confirmation;
  creating a schedule is itself confirmed. Schedules are Windows Task Scheduler tasks under "Jarvis\\".
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from jarvis.tools.base import RiskTier, Tool, ToolError, ToolResult, coerce_args, validate_args

ROUTINE_TOOLS = {
    "save_routine", "run_routine", "list_routines", "delete_routine", "start_recording", "stop_recording",
    "schedule_routine", "unschedule_routine",
}  # fmt: skip
NOT_RECORDED = ROUTINE_TOOLS | {"undo_last", "remember", "forget"}
NAME = re.compile(r"^[a-z0-9][a-z0-9 _-]{0,39}$")
MAX_STEPS = 20
TASK_FOLDER = "Jarvis"


def clean_name(name: str) -> str:
    """'Work Mode routine' -> 'work mode'. Names are also Task Scheduler names, so the character set is strict."""
    name = re.sub(r"\s+", " ", name.strip().lower())
    name = re.sub(r"\s+routine$", "", name)
    if not NAME.match(name):
        raise ToolError("a routine name is 1-40 letters, digits, spaces, '-' or '_'")
    return name


@dataclass
class Routine:
    name: str
    steps: list[dict[str, Any]]
    source: str = "spoken"  # spoken | recorded
    created: float = field(default_factory=time.time)
    schedule: str = ""


class RoutineStore:
    """Routines in a small JSON file (`.jarvis/routines.json`), readable and editable by hand."""

    def __init__(self, path: Path | None):
        self.path = path
        self.items: dict[str, Routine] = {}
        if path is not None and path.exists():
            for raw in json.loads(path.read_text(encoding="utf-8")):
                self.items[raw["name"]] = Routine(**raw)

    def save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = [asdict(r) for r in sorted(self.items.values(), key=lambda r: r.name)]
        self.path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def put(self, routine: Routine) -> None:
        self.items[routine.name] = routine
        self.save()

    def delete(self, name: str) -> Routine | None:
        routine = self.items.pop(name, None)
        self.save()
        return routine

    def names(self) -> list[str]:
        return sorted(self.items)

    def find(self, spoken: str) -> Routine | None:
        """Exact name, or the name with/without a trailing 'mode', or a unique name containing the words."""
        key = re.sub(r"\s+", " ", spoken.strip().lower()).removesuffix(" routine")
        for candidate in (key, f"{key} mode", key.removesuffix(" mode")):
            if candidate in self.items:
                return self.items[candidate]
        hits = [r for n, r in self.items.items() if key and key in n]
        return hits[0] if len(hits) == 1 else None


class RoutineManager:
    """Holds the store, the recorder and the agent the steps run through."""

    def __init__(self, store: RoutineStore):
        self.store = store
        self.agent: Any = None
        self.recording: str | None = None
        self.recorded: list[dict[str, Any]] = []

    def bind(self, agent: Any) -> None:
        self.agent = agent
        agent.on_action = self.observe

    # ----------------------------------------------------------- recording
    def observe(self, name: str, args: dict[str, Any], outcome: dict[str, Any]) -> None:
        if self.recording is None or name in NOT_RECORDED or not outcome.get("ok"):
            return
        if outcome.get("tier", 0) < RiskTier.REVERSIBLE:
            return  # lookups are not part of a routine
        if len(self.recorded) < MAX_STEPS:
            self.recorded.append({"tool": name, "args": dict(args)})

    # ---------------------------------------------------------- validation
    def step_tier(self, step: dict[str, Any]) -> RiskTier:
        tool = self.agent.registry.get(step.get("tool", ""))
        if tool is None:
            raise ToolError(f"there is no tool named {step.get('tool')!r}")
        if tool.name in ROUTINE_TOOLS:
            raise ToolError("a routine cannot run routine tools")
        args = coerce_args(tool.parameters, step.get("args") or {})
        problems = validate_args(tool.parameters, args)
        if problems:
            raise ToolError(f"step {tool.name}: " + "; ".join(problems))
        step["args"] = args
        return max(tool.risk, tool.risk_for(args))

    def check(self, steps: list[dict[str, Any]]) -> RiskTier:
        if not steps:
            raise ToolError("a routine needs at least one step")
        if len(steps) > MAX_STEPS:
            raise ToolError(f"a routine has at most {MAX_STEPS} steps")
        top = max(self.step_tier(s) for s in steps)
        if top >= RiskTier.SYSTEM:
            raise ToolError("a routine cannot contain a step that is never allowed")
        return top

    # ---------------------------------------------------------------- run
    def run(self, routine: Routine) -> ToolResult:
        agent = self.agent
        needs = []
        for step in routine.steps:
            tool = agent.registry.get(step["tool"])
            tier = max(tool.risk, tool.risk_for(step["args"])) if tool else RiskTier.READ
            needs.append(agent.policy.decide(tier).value == "confirm")
        approved: bool | None = None
        if sum(needs) >= 2:
            plan = "; ".join(
                agent.registry.get(s["tool"]).describe_call(s["args"])
                for s, n in zip(routine.steps, needs, strict=True)
                if n
            )
            approved = bool(agent.confirmer(f"Routine {routine.name}: {plan}", RiskTier.DESTRUCTIVE))
        done, failed = [], []
        for step, need in zip(routine.steps, needs, strict=True):
            observation, outcome = agent.execute(step["tool"], step["args"], approved if need else None)
            (done if outcome.get("ok") else failed).append(f"{step['tool']}: {observation.splitlines()[0][:100]}")
        text = f"Ran {routine.name}: {len(done)} of {len(routine.steps)} steps worked."
        if failed:
            text += " Failed: " + "; ".join(failed)
        return ToolResult(not failed or bool(done), text, {"done": len(done), "failed": len(failed)})


def _steps_schema() -> dict[str, Any]:
    return {
        "type": "array",
        "description": 'Steps in order, e.g. [{"tool": "open_app", "args": {"name": "spotify"}}]',
    }


class SaveRoutine(Tool):
    name = "save_routine"
    description = (
        "Save a named routine: tool calls to run together later, e.g. 'work mode' = open VS Code, open Spotify, "
        "volume 30. Steps use the same tool names and arguments as normal calls."
    )
    parameters = {
        "type": "object",
        "properties": {"name": {"type": "string"}, "steps": _steps_schema()},
        "required": ["name", "steps"],
    }
    risk = RiskTier.REVERSIBLE

    def __init__(self, manager: RoutineManager):
        self.manager = manager

    def describe_call(self, args: dict[str, Any]) -> str:
        return f"Save routine {args.get('name')!r} with {len(args.get('steps') or [])} steps"

    def run(self, args: dict[str, Any]) -> ToolResult:
        name = clean_name(args["name"])
        steps = [s for s in args["steps"] if isinstance(s, dict)]
        if len(steps) != len(args["steps"]):
            raise ToolError('each step is an object like {"tool": "...", "args": {...}}')
        steps = [{"tool": s.get("tool", ""), "args": s.get("args") or s.get("arguments") or {}} for s in steps]
        self.manager.check(steps)
        previous = self.manager.store.items.get(name)
        self.manager.store.put(Routine(name, steps))
        listing = ", ".join(s["tool"] for s in steps)
        undo = {"name": name, "previous": asdict(previous) if previous else None}
        return ToolResult(True, f"Saved routine {name}: {listing}.", {"name": name}, undo=undo)

    def undo(self, undo: dict[str, Any]) -> ToolResult:
        if undo["previous"]:
            self.manager.store.put(Routine(**undo["previous"]))
            return ToolResult(True, f"Restored the earlier {undo['name']} routine.")
        self.manager.store.delete(undo["name"])
        return ToolResult(True, f"Removed routine {undo['name']}.")


class RunRoutine(Tool):
    name = "run_routine"
    parameters = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}
    risk = RiskTier.REVERSIBLE  # each step is gated and confirmed on its own

    def __init__(self, manager: RoutineManager):
        self.manager = manager

    @property
    def description(self) -> str:  # lists the saved names, so the model can map "my work setup" to one
        names = ", ".join(self.manager.store.names()[:15]) or "none yet"
        return f"Run a saved routine by name. Saved routines: {names}."

    def describe_call(self, args: dict[str, Any]) -> str:
        return f"Run routine {args.get('name')!r}"

    def run(self, args: dict[str, Any]) -> ToolResult:
        routine = self.manager.store.find(args["name"])
        if routine is None:
            names = ", ".join(self.manager.store.names()) or "none"
            raise ToolError(f"no routine called {args['name']!r}; saved: {names}")
        return self.manager.run(routine)


class ListRoutines(Tool):
    name = "list_routines"
    description = "List saved routines and their steps and schedules."
    parameters = {"type": "object", "properties": {}, "required": []}

    def __init__(self, manager: RoutineManager):
        self.manager = manager

    def run(self, args: dict[str, Any]) -> ToolResult:
        rows = []
        for r in self.manager.store.items.values():
            when = f" ({r.schedule})" if r.schedule else ""
            rows.append(f"{r.name}{when}: " + ", ".join(s["tool"] for s in r.steps))
        return ToolResult(True, "; ".join(rows) or "No routines saved yet.")


class DeleteRoutine(Tool):
    name = "delete_routine"
    description = "Delete a saved routine (and its schedule)."
    parameters = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}
    risk = RiskTier.DESTRUCTIVE

    def __init__(self, manager: RoutineManager):
        self.manager = manager

    def describe_call(self, args: dict[str, Any]) -> str:
        return f"Delete routine {args.get('name')!r}"

    def run(self, args: dict[str, Any]) -> ToolResult:
        routine = self.manager.store.find(args["name"])
        if routine is None:
            raise ToolError(f"no routine called {args['name']!r}")
        if routine.schedule:
            unschedule(routine.name)
        self.manager.store.delete(routine.name)
        return ToolResult(True, f"Deleted routine {routine.name}.")


class StartRecording(Tool):
    name = "start_recording"
    description = (
        "Start recording a routine by demonstration: the actions the user has Jarvis do next are saved "
        "under this name when they say stop recording."
    )
    parameters = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}

    def __init__(self, manager: RoutineManager):
        self.manager = manager

    def run(self, args: dict[str, Any]) -> ToolResult:
        name = clean_name(args["name"])
        self.manager.recording, self.manager.recorded = name, []
        return ToolResult(True, f"Recording {name}. Tell me what to do, then say stop recording.")


class StopRecording(Tool):
    name = "stop_recording"
    description = "Stop recording and save the recorded actions as the routine."
    parameters = {"type": "object", "properties": {}, "required": []}
    risk = RiskTier.REVERSIBLE

    def __init__(self, manager: RoutineManager):
        self.manager = manager

    def run(self, args: dict[str, Any]) -> ToolResult:
        m = self.manager
        if m.recording is None:
            raise ToolError("I'm not recording a routine")
        name, steps = m.recording, m.recorded
        m.recording, m.recorded = None, []
        if not steps:
            return ToolResult(True, f"Nothing was recorded for {name}, so I saved nothing.")
        m.check(steps)
        m.store.put(Routine(name, steps, source="recorded"))
        listing = ", ".join(s["tool"] for s in steps)
        return ToolResult(True, f"Saved routine {name} with {len(steps)} steps: {listing}.", undo={"name": name})

    def undo(self, undo: dict[str, Any]) -> ToolResult:
        self.manager.store.delete(undo["name"])
        return ToolResult(True, f"Removed routine {undo['name']}.")


# ------------------------------------------------------------------ schedules

WHEN = re.compile(
    r"^(?:(?P<logon>logon|login|at login|at sign-?in)|"
    r"(?P<freq>daily|weekdays|weekly (?P<day>mon|tue|wed|thu|fri|sat|sun))\s+(?P<h>[01]?\d|2[0-3]):(?P<m>[0-5]\d))$"
)


# "wifi Office Net": run when Windows connects to that network. Names keep their case (the event filter is exact) and
# are limited to characters that are safe inside the XPath query.
WIFI = re.compile(
    r"^(?:wi-?fi|on wi-?fi|network|connect(?:ed)? to)\s+(?P<net>[A-Za-z0-9 _.\-()]{1,32})$", re.IGNORECASE
)
NETWORK_LOG = "Microsoft-Windows-NetworkProfile/Operational"
WHEN_HELP = "when is 'daily HH:MM', 'weekdays HH:MM', 'weekly mon HH:MM', 'logon' or 'wifi <network name>'"


def normalise_when(when: str) -> str:
    """The stored form of `when`: lower case, except a Wi-Fi network's name. ToolError if it is not understood."""
    raw = " ".join(when.split())
    wifi = WIFI.match(raw)
    if wifi:
        return f"wifi {wifi['net'].strip()}"
    if not WHEN.match(raw.lower()):
        raise ToolError(WHEN_HELP)
    return raw.lower()


def wifi_query(network: str) -> str:
    """Event 10000 = connected. Its Name is the Windows profile name, Description the network's own name (SSID)."""
    return (
        f"*[System[Provider[@Name='Microsoft-Windows-NetworkProfile'] and EventID=10000]] and "
        f"*[EventData[Data[@Name='Name']='{network}' or Data[@Name='Description']='{network}']]"
    )


def schtasks_args(name: str, when: str, command: str) -> list[str]:
    when = normalise_when(when)
    base = ["schtasks", "/Create", "/F", "/TN", f"{TASK_FOLDER}\\{name}", "/TR", command]
    wifi = WIFI.match(when)
    if wifi:
        return [*base, "/SC", "ONEVENT", "/EC", NETWORK_LOG, "/MO", wifi_query(wifi["net"])]
    m = WHEN.match(when)
    if m["logon"]:
        return [*base, "/SC", "ONLOGON"]
    at = f"{int(m['h']):02d}:{m['m']}"
    if m["freq"] == "daily":
        return [*base, "/SC", "DAILY", "/ST", at]
    if m["freq"] == "weekdays":
        return [*base, "/SC", "WEEKLY", "/D", "MON,TUE,WED,THU,FRI", "/ST", at]
    return [*base, "/SC", "WEEKLY", "/D", m["day"].upper(), "/ST", at]


def routine_command(name: str) -> str:
    """The command Task Scheduler runs. `name` passed clean_name, so it holds no quotes or shell characters."""
    from jarvis.startup import launcher

    return f'{launcher()} --routine "{name}"'


def _schtasks(args: list[str]) -> str:
    proc = subprocess.run(args, capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        raise ToolError((proc.stderr or proc.stdout).strip() or "Task Scheduler refused")
    return proc.stdout.strip()


def is_logon(when: str) -> bool:
    m = WHEN.match(" ".join(when.split()).lower())
    return bool(m and m["logon"])


def apply_schedule(name: str, when: str, runner=None, reg=None) -> None:
    """Sign-in schedules use the per-user Run key (Task Scheduler sign-in triggers need admin); timed ones use
    Task Scheduler. Any schedule of the other kind is removed, so a routine has exactly one."""
    from jarvis.startup import REGISTRY, routine_value

    runner, reg = runner or _schtasks, reg or REGISTRY
    command = routine_command(name)
    if is_logon(when):
        reg.set(routine_value(name), command)
        _delete_task(name, runner)
    else:
        runner(schtasks_args(name, when, command))
        reg.delete(routine_value(name))


def _delete_task(name: str, runner) -> None:
    try:
        runner(["schtasks", "/Delete", "/F", "/TN", f"{TASK_FOLDER}\\{name}"])
    except ToolError:
        pass  # already gone


def unschedule(name: str, runner=None, reg=None) -> None:
    from jarvis.startup import REGISTRY, routine_value

    _delete_task(name, runner or _schtasks)
    (reg or REGISTRY).delete(routine_value(name))


class ScheduleRoutine(Tool):
    name = "schedule_routine"
    description = (
        "Run a saved routine automatically: when = 'daily 09:00', 'weekdays 08:30', 'weekly mon 10:00', 'logon' "
        "or 'wifi <network name>' (each time the laptop connects to that network). "
        "Only routines whose steps need no confirmation can be scheduled."
    )
    parameters = {
        "type": "object",
        "properties": {"name": {"type": "string"}, "when": {"type": "string"}},
        "required": ["name", "when"],
    }
    risk = RiskTier.DESTRUCTIVE  # persistent automation that runs unattended: always confirmed

    def __init__(self, manager: RoutineManager, runner=None, reg=None):
        self.manager = manager
        self.runner = runner
        self.reg = reg

    def describe_call(self, args: dict[str, Any]) -> str:
        return f"Run routine {args.get('name')!r} automatically ({args.get('when')})"

    def run(self, args: dict[str, Any]) -> ToolResult:
        routine = self.manager.store.find(args["name"])
        if routine is None:
            raise ToolError(f"no routine called {args['name']!r}")
        if self.manager.check(routine.steps) >= RiskTier.DESTRUCTIVE:
            raise ToolError(f"{routine.name} has steps that need confirmation; scheduled routines run unattended")
        when = normalise_when(args["when"])  # validates `when` before anything changes
        apply_schedule(routine.name, when, self.runner, self.reg)
        previous = routine.schedule
        routine.schedule = when
        self.manager.store.put(routine)
        return ToolResult(True, f"{routine.name} will run {when}.", undo={"name": routine.name, "previous": previous})

    def undo(self, undo: dict[str, Any]) -> ToolResult:
        routine = self.manager.store.items.get(undo["name"])
        if routine is None:
            return ToolResult(False, "That routine no longer exists.")
        if undo["previous"]:
            apply_schedule(routine.name, undo["previous"], self.runner, self.reg)
        else:
            unschedule(routine.name, self.runner, self.reg)
        routine.schedule = undo["previous"]
        self.manager.store.put(routine)
        return ToolResult(True, f"Put the {routine.name} schedule back.")


class UnscheduleRoutine(Tool):
    name = "unschedule_routine"
    description = "Stop running a routine automatically (the routine itself is kept)."
    parameters = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}
    risk = RiskTier.REVERSIBLE

    def __init__(self, manager: RoutineManager):
        self.manager = manager

    def run(self, args: dict[str, Any]) -> ToolResult:
        routine = self.manager.store.find(args["name"])
        if routine is None or not routine.schedule:
            raise ToolError(f"{args['name']!r} is not scheduled")
        unschedule(routine.name)
        routine.schedule = ""
        self.manager.store.put(routine)
        return ToolResult(True, f"{routine.name} will no longer run automatically.")


def build(manager: RoutineManager) -> list[Tool]:
    return [
        SaveRoutine(manager),
        RunRoutine(manager),
        ListRoutines(manager),
        DeleteRoutine(manager),
        StartRecording(manager),
        StopRecording(manager),
        ScheduleRoutine(manager),
        UnscheduleRoutine(manager),
    ]
