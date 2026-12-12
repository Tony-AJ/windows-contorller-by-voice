# ADR-0003: Risk tiers and policy gate

Status: accepted (2026-12-12)

| Tier | Meaning | Policy |
|---|---|---|
| 0 READ | observes only | run |
| 1 REVERSIBLE | state change, easy undo | run, log, undo entry |
| 2 DESTRUCTIVE | hard to undo, or leaves the machine | user confirmation |
| 3 SYSTEM | machine-wide / admin | denied until the elevated broker exists; then confirm + PIN |

Rules:
- The effective tier is `max(declared, risk_for(args))`: arguments can raise a tier, nothing can lower it.
- Confirmation comes from the user via a `Confirmer` (text now, voice in Phase 2), never from the model.
- Every decision and result goes to the JSONL audit log.
- Deletes go to the Recycle Bin; overwrites keep a backup in the undo journal.
