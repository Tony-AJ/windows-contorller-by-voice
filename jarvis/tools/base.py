"""The tool interface every action goes through (docs/adr/0002, 0003)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any


class RiskTier(IntEnum):
    READ = 0  # observes only: list windows, battery, search files
    REVERSIBLE = 1  # changes state, easy to undo: open app, volume, move window
    DESTRUCTIVE = 2  # hard to undo or leaves the machine: delete, overwrite, send, install
    SYSTEM = 3  # machine-wide: registry, services, admin, shutdown


@dataclass
class ToolResult:
    ok: bool
    output: str
    data: dict[str, Any] = field(default_factory=dict)
    undo: dict[str, Any] | None = None  # what `Tool.undo` needs to reverse this call


class ToolError(Exception):
    """A tool refused or failed in a way the model should hear about."""


class Tool(ABC):
    name: str = ""
    description: str = ""
    parameters: dict[str, Any] = {"type": "object", "properties": {}, "required": []}
    risk: RiskTier = RiskTier.READ

    def risk_for(self, args: dict[str, Any]) -> RiskTier:
        """Tier for this call. May raise above `risk` for dangerous arguments; never lowers it."""
        return self.risk

    def describe_call(self, args: dict[str, Any]) -> str:
        """One plain sentence for confirmations and the audit log."""
        shown = ", ".join(f"{k}={v!r}" for k, v in args.items())
        return f"{self.name}({shown})"

    @abstractmethod
    def run(self, args: dict[str, Any]) -> ToolResult: ...

    def undo(self, undo: dict[str, Any]) -> ToolResult:
        return ToolResult(False, f"{self.name} cannot be undone")

    def schema(self) -> dict[str, Any]:
        """OpenAI-style function schema sent to the model."""
        return {
            "type": "function",
            "function": {"name": self.name, "description": self.description, "parameters": self.parameters},
        }


_TYPES = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "object": dict,
    "array": list,
}


def validate_args(schema: dict[str, Any], args: dict[str, Any]) -> list[str]:
    """Problems with `args` against a flat JSON schema: required, unknown, type, enum. Empty means valid."""
    problems: list[str] = []
    props: dict[str, Any] = schema.get("properties", {})
    for name in schema.get("required", []):
        if name not in args:
            problems.append(f"missing required argument {name!r}")
    for name, value in args.items():
        spec = props.get(name)
        if spec is None:
            problems.append(f"unknown argument {name!r}")
            continue
        expected = _TYPES.get(spec.get("type", ""))
        if expected and (not isinstance(value, expected) or (spec["type"] != "boolean" and isinstance(value, bool))):
            problems.append(f"argument {name!r} must be {spec['type']}")
            continue
        if "enum" in spec and value not in spec["enum"]:
            problems.append(f"argument {name!r} must be one of {spec['enum']}")
        if spec.get("type") in ("integer", "number"):
            if "minimum" in spec and value < spec["minimum"]:
                problems.append(f"argument {name!r} must be >= {spec['minimum']}")
            if "maximum" in spec and value > spec["maximum"]:
                problems.append(f"argument {name!r} must be <= {spec['maximum']}")
    return problems
