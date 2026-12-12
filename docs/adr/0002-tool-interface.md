# ADR-0002: Tool interface

Status: accepted (2026-12-12)

## Decision
Every action is a `Tool` (`jarvis/tools/base.py`): name, description, flat JSON-schema parameters, declared `RiskTier`, `risk_for(args)`, `describe_call(args)`, `run(args) -> ToolResult`, optional `undo(...)`. Schemas are OpenAI function-calling shaped (also MCP-compatible).

Arguments are validated against the schema in code before the policy gate; invalid calls go back to the model as an error, never "fixed up".

Typed tools are preferred; raw PowerShell is one tool among many, behind its own parser and allowlist (Phase 1).

## Why
Typed tools are testable, auditable, give the policy gate something to judge, and let Phase 3 retrieve a relevant subset instead of sending every schema.
