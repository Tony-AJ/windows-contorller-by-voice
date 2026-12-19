from jarvis.llm.providers import MockProvider, UsageMeter
from jarvis.orchestrator.agent_loop import Agent, Limits, is_question
from jarvis.orchestrator.fast_path import FastPath
from jarvis.orchestrator.session import Session
from jarvis.tools.base import RiskTier, Tool, ToolError, ToolResult, coerce_args
from jarvis.tools.registry import ToolRegistry


class Counter(Tool):
    name = "set_level"
    description = "Set a level."
    parameters = {
        "type": "object",
        "properties": {"level": {"type": "integer", "minimum": 0, "maximum": 100}, "loud": {"type": "boolean"}},
        "required": ["level"],
    }
    risk = RiskTier.REVERSIBLE

    def __init__(self, actual=None):
        self.calls: list[int] = []
        self.actual = actual  # what the machine "really" ends at, for verify

    def run(self, args):
        self.calls.append(args["level"])
        return ToolResult(True, f"Level {args['level']}.", {"level": args["level"]})

    def verify(self, args, result):
        if self.actual is not None and self.actual != result.data["level"]:
            return f"level reads {self.actual}"
        return None


class Remove(Tool):
    name = "remove"
    description = "Delete a thing."
    parameters = {"type": "object", "properties": {"what": {"type": "string"}}, "required": ["what"]}
    risk = RiskTier.DESTRUCTIVE

    def __init__(self):
        self.removed: list[str] = []

    def describe_call(self, args):
        return f"Delete {args['what']}"

    def run(self, args):
        self.removed.append(args["what"])
        return ToolResult(True, f"Deleted {args['what']}.")


class Broken(Tool):
    name = "broken"
    description = "Always fails."
    parameters = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": []}

    def run(self, args):
        raise ToolError("the thing is not there")


def tc(*calls):
    return {"tool_calls": [{"name": n, "arguments": a} for n, a in calls]}


def make(script, *tools, confirm=True, **limits):
    asked: list[str] = []
    provider = MockProvider(script, meter=UsageMeter())
    a = Agent(
        provider,
        ToolRegistry(tools),
        confirmer=lambda d, t: asked.append(d) or confirm,
        limits=Limits(max_steps=8, **limits),
    )
    return a, asked, provider


# ------------------------------------------------------------------ ASK


def test_question_ends_turn_as_asked():
    a, _, _ = make(["Do you mean the volume or the brightness?"], Counter())
    r = a.run("set it to 50")
    assert r.stop_reason == "asked" and not r.tool_calls


def test_is_question():
    assert is_question('Which file, "a.txt" or "b.txt"?')
    assert not is_question("Done. Volume is 30.")


# ------------------------------------------------------------ plan preview


def test_two_risky_calls_confirmed_once():
    rm = Remove()
    a, asked, _ = make([tc(("remove", {"what": "a.txt"}), ("remove", {"what": "b.txt"})), "Both deleted."], rm)
    r = a.run("delete a.txt and b.txt")
    assert len(asked) == 1 and "2 steps" in asked[0] and "a.txt" in asked[0] and "b.txt" in asked[0]
    assert rm.removed == ["a.txt", "b.txt"] and r.stop_reason == "answered"


def test_declined_plan_runs_nothing():
    rm = Remove()
    a, asked, _ = make([tc(("remove", {"what": "a.txt"}), ("remove", {"what": "b.txt"})), "Okay."], rm, confirm=False)
    r = a.run("delete a.txt and b.txt")
    assert len(asked) == 1 and rm.removed == []
    assert all(c["decision"] == "declined" for c in r.tool_calls)


def test_single_risky_call_asks_normally():
    rm = Remove()
    a, asked, _ = make([tc(("remove", {"what": "a.txt"})), "Deleted."], rm)
    a.run("delete a.txt")
    assert asked == ["Delete a.txt"]


# ----------------------------------------------------------- verify after act


def test_failed_verification_is_a_failed_call():
    tool = Counter(actual=10)
    a, _, provider = make([tc(("set_level", {"level": 30})), "It did not stick."], tool)
    r = a.run("set level 30")
    call = r.tool_calls[0]
    assert call["decision"] == "verify_failed" and not call["ok"]
    observation = provider.requests[1]["messages"][-1]["content"]
    assert "Verification failed: level reads 10" in observation


def test_passing_verification_is_ok():
    a, _, _ = make([tc(("set_level", {"level": 30})), "Done."], Counter(actual=30))
    assert a.run("set level 30").tool_calls[0]["ok"]


# --------------------------------------------------------- retry budget


def test_abstains_after_repeated_failures():
    script = [tc(("broken", {"n": i})) for i in range(3)] + ["I couldn't do that because the thing is not there."]
    a, _, provider = make(script, Broken(), max_failures=3)
    r = a.run("do the thing")
    assert r.stop_reason == "abstained" and "not there" in r.answer
    assert provider.requests[-1]["tools"] == []  # the model got no tools after the budget ran out


def test_declines_do_not_count_as_failures():
    rm = Remove()
    script = [tc(("remove", {"what": f"f{i}"})) for i in range(3)] + ["Okay, nothing deleted."]
    a, _, _ = make(script, rm, confirm=False, max_failures=2)
    assert a.run("delete stuff").stop_reason == "answered"


def test_empty_reply_gets_one_nudge():
    a, _, provider = make([tc(("set_level", {"level": 5})), "", "Level is 5."], Counter())
    r = a.run("set level 5")
    assert r.answer == "Level is 5."
    assert "empty" in provider.requests[-1]["messages"][-1]["content"]


# --------------------------------------------------------------- coercion


def test_coerce_args_fixes_only_clear_slips():
    schema = Counter.parameters
    assert coerce_args(schema, {"level": "25", "loud": "true"}) == {"level": 25, "loud": True}
    assert coerce_args(schema, {"level": "twenty"}) == {"level": "twenty"}
    assert coerce_args(schema, {"level": 7}) == {"level": 7}


def test_string_number_runs():
    tool = Counter()
    a, _, _ = make([tc(("set_level", {"level": "25"})), "Done."], tool)
    a.run("set level 25")
    assert tool.calls == [25]


# --------------------------------------------------- conversation context


def test_previous_turn_tools_reach_the_next_turn():
    tool = Counter()
    a, _, provider = make(
        [tc(("set_level", {"level": 40})), "Set to 40.", tc(("set_level", {"level": 20})), "Now 20."], tool
    )
    s = Session(a)
    s.handle("set level 40")
    s.handle("make it 20")
    messages = provider.requests[-2]["messages"]
    notes = [m["content"] for m in messages if m["role"] == "system" and "previous turn" in m["content"]]
    assert notes and "set_level(level=40) ok" in notes[0]


def test_history_is_cut_at_turn_boundaries():
    a, _, _ = make(["ok"] * 10, Counter())
    s = Session(a)
    for i in range(8):
        s.history += [{"role": "user", "content": f"u{i}"}, {"role": "assistant", "content": "a"}]
        s.history.append({"role": "system", "content": "Tools used in the previous turn: x"})
    recent = s.recent_history()
    assert recent[0]["role"] == "user" and sum(m["role"] == "user" for m in recent) == 6


# ------------------------------------------------------------- fast path


def test_my_app_reference_goes_to_the_agent():
    fast = FastPath(app_resolver=lambda name: name in {"notepad", "spotify"})
    assert fast.match("open my music app") is None
    assert fast.match("open music").tool == "open_path"
    assert fast.match("open spotify app").tool == "open_app"


# ------------------------------------------------------------- eval dry run


def test_dry_run_fails_on_missing_input_but_not_on_fixture(tmp_path):
    from evals.runner import DryRun
    from jarvis.tools.files import DeletePath

    real = tmp_path / "real.txt"
    real.write_text("x")
    fixture = tmp_path / "fixture.txt"
    dry = DryRun(DeletePath(), frozenset({str(fixture).lower()}))
    assert dry.run({"path": str(real)}).ok
    assert dry.run({"path": str(fixture)}).ok
    missing = dry.run({"path": str(tmp_path / "nope.txt")})
    assert not missing.ok and "does not exist" in missing.output
    assert real.exists()  # dry run never deletes


def test_combine_multi_turn_results():
    from evals.runner import combine
    from jarvis.orchestrator.agent_loop import TurnResult

    a = TurnResult("one", tool_calls=[{"tool": "x"}], via="fast")
    b = TurnResult("two", answer="done", stop_reason="answered", tool_calls=[{"tool": "y"}], via="agent")
    merged = combine([a, b])
    assert [c["tool"] for c in merged.tool_calls] == ["x", "y"] and merged.answer == "done"
    assert b.tool_calls == [{"tool": "y"}]  # inputs untouched


def test_file_tools_verify_real_state(tmp_path, monkeypatch):
    import os

    import send2trash

    from jarvis.tools.files import CreateFolder, DeletePath, MovePath

    monkeypatch.setattr(send2trash, "send2trash", os.remove)  # keep the real Recycle Bin clean

    folder = tmp_path / "Reports"
    created = CreateFolder().run({"path": str(folder)})
    assert CreateFolder().verify({}, created) is None
    folder.rmdir()
    assert "does not exist" in CreateFolder().verify({}, created)

    src = tmp_path / "a.txt"
    src.write_text("x")
    moved = MovePath().run({"source": str(src), "destination": str(tmp_path / "b.txt")})
    assert MovePath().verify({}, moved) is None
    src.write_text("back again")  # something recreated the source
    assert "still there" in MovePath().verify({}, moved)

    gone = DeletePath().run({"path": str(src)})
    assert DeletePath().verify({}, gone) is None


def test_empty_argument_name_dropped():
    assert coerce_args(Counter.parameters, {"": "", "level": 3}) == {"level": 3}
    assert coerce_args(Counter.parameters, {"level": 3, "loud": None}) == {"level": 3}
    assert coerce_args(Counter.parameters, {"level": None}) == {"level": None}  # required: left for validation


def test_repeating_a_failed_call_uses_up_the_budget():
    script = [tc(("broken", {"n": 1}))] * 4 + ["I couldn't: the thing is not there."]
    a, _, _ = make(script, Broken(), max_failures=3)
    r = a.run("do the thing")
    assert r.stop_reason == "abstained"
    assert [c["decision"] for c in r.tool_calls].count("repeat") == 2


def test_malformed_tool_call_retried_once_with_a_hint():
    from jarvis.llm.providers import MalformedResponse

    class Flaky:
        name, model = "mock", "flaky"

        def __init__(self, fails):
            self.fails, self.requests = fails, []

        def chat(self, messages, tools=None):
            self.requests.append(list(messages))
            if self.fails:
                self.fails -= 1
                raise MalformedResponse("bad tool call", "mock")
            return MockProvider(["Done."], meter=UsageMeter()).chat(messages, tools)

    flaky = Flaky(1)
    r = Agent(flaky, ToolRegistry([Counter()])).run("hi")
    assert r.answer == "Done." and "could not be parsed" in flaky.requests[-1][-1]["content"]
    import pytest

    with pytest.raises(MalformedResponse):
        Agent(Flaky(2), ToolRegistry([Counter()])).run("hi")


def test_repeating_a_successful_call_forces_an_answer():
    script = [tc(("set_level", {"level": 5}))] * 3 + ["Level is 5."]
    a, _, provider = make(script, Counter())
    r = a.run("what level")
    assert r.answer == "Level is 5." and r.stop_reason == "answered"
    assert provider.requests[-1]["tools"] == []


def test_none_text_for_optional_argument_is_dropped():
    assert coerce_args(Counter.parameters, {"level": 3, "loud": "None"}) == {"level": 3}
    assert coerce_args(Counter.parameters, {"level": "null"}) == {"level": "null"}  # required: left for validation
