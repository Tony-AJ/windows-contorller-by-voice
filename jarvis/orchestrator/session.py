"""One conversation: routes each request to the fast path or the agent, keeps short history."""

from __future__ import annotations

import time
from typing import Any

from jarvis.llm.providers import LLMError
from jarvis.orchestrator.agent_loop import Agent, TurnResult
from jarvis.orchestrator.fast_path import FastPath

HISTORY_TURNS = 6


def actions_note(result: TurnResult) -> str:
    """What the turn did, for later references ("close it", "do that again"). Kept out of the reply text."""
    done = []
    for c in result.tool_calls[-6:]:
        args = ", ".join(f"{k}={v!r}" for k, v in c["arguments"].items())
        done.append(f"{c['tool']}({args}) {'ok' if c.get('ok') else c.get('decision', 'failed')}")
    return "Tools used in the previous turn: " + "; ".join(done) if done else ""


class Session:
    def __init__(self, agent: Agent, fast_path: FastPath | None = None, memory: Any = None):
        self.agent = agent
        self.fast_path = fast_path
        self.memory = memory if memory is not None else agent.memory
        self.history: list[dict[str, Any]] = []

    def handle(self, text: str) -> TurnResult:
        started = time.perf_counter()
        match = self.fast_path.match(text) if self.fast_path else None
        if match is not None:
            result = self._run_fast(text, match)
        else:
            try:
                result = self.agent.run(text, self.recent_history())
            except LLMError as exc:  # spoken and printed instead of crashing the voice loop
                result = TurnResult(request=text, answer="I can't reach the language model right now.")
                result.stop_reason = f"provider_error: {exc.kind}: {exc}"
            result.via = "agent"
        result.total_ms = round((time.perf_counter() - started) * 1000, 1)
        if self.memory is not None and not result.stop_reason.startswith("provider_error"):
            try:
                self.memory.record_turn(text, result)
            except Exception as exc:  # memory must never break a turn
                self.agent.audit.write("memory_error", error=f"{type(exc).__name__}: {exc}")
        self.history += [{"role": "user", "content": text}, {"role": "assistant", "content": result.answer}]
        note = actions_note(result)
        if note:
            self.history.append({"role": "system", "content": note})
        return result

    def recent_history(self) -> list[dict[str, Any]]:
        """The last HISTORY_TURNS turns, cut at a user message so a turn is never split."""
        starts = [i for i, m in enumerate(self.history) if m["role"] == "user"]
        return self.history[starts[-HISTORY_TURNS] :] if len(starts) > HISTORY_TURNS else list(self.history)

    def _run_fast(self, text: str, match) -> TurnResult:
        self.agent.audit.write("request", text=text, via="fast_path", intent=match.intent)
        observation, outcome = self.agent.execute(match.tool, match.args)
        record = {"tool": match.tool, "arguments": match.args, **outcome}
        if outcome.get("ok"):
            answer = observation
        elif outcome.get("decision") == "declined":
            answer = "Okay, I won't."
        else:
            answer = observation.removeprefix("Error: ").removeprefix("Refused: ")
            answer = answer[:1].upper() + answer[1:]
        calls = [record, *self.agent.drain_nested()]  # a routine's steps, when the fast path ran one
        result = TurnResult(request=text, answer=answer, stop_reason="answered", tool_calls=calls)
        result.steps.append({"step": 1, "text": "", "calls": [record], "fast_path": match.intent})
        result.via = "fast"
        self.agent.audit.write("turn_end", stop_reason="answered", answer=answer, via="fast_path")
        return result
