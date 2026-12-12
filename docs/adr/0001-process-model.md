# ADR-0001: Process model

Status: accepted (2026-12-12)

## Decision
Python. Separate processes for voice I/O, orchestrator, tool executor and (later) an elevated broker. Phase 0–2 run the executor in-process. It moves out of process at the start of Phase 5, before UI automation (the first tools that can hang) lands. Revised 2026-12-12: Phase 2 tools are short Win32/COM calls, and the voice loop already runs each turn on a worker thread, so a slow tool cannot block listening or barge-in.

## Why
A hung or crashed tool must not take the assistant down, and the kill switch must be able to stop actions without stopping listening. Only the broker ever holds admin rights.

## Consequences
Tool calls cross a process boundary (local IPC, JSON). Tools must be serialisable: arguments and results are plain JSON.
