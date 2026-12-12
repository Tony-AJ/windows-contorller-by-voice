# ADR-0001: Process model

Status: accepted (2026-12-12)

## Decision
Python. Separate processes for voice I/O, orchestrator, tool executor and (later) an elevated broker. Phase 0–1 run the executor in-process for speed of development; it moves out of process in Phase 2, before any tool that can hang (UI automation) lands.

## Why
A hung or crashed tool must not take the assistant down, and the kill switch must be able to stop actions without stopping listening. Only the broker ever holds admin rights.

## Consequences
Tool calls cross a process boundary (local IPC, JSON). Tools must be serialisable: arguments and results are plain JSON.
