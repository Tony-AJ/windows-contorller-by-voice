import json

from jarvis.orchestrator.audit import AuditLog


def test_audit_log_rotates_and_keeps_a_few(tmp_path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path, max_bytes=200, keep=2)
    for i in range(40):
        log.write("tool_run", n=i, pad="x" * 40)
    files = sorted(p.name for p in tmp_path.iterdir())
    assert files == ["audit.1.jsonl", "audit.2.jsonl", "audit.jsonl"]
    assert path.stat().st_size < 400
    last = json.loads(path.read_text(encoding="utf-8").splitlines()[-1])
    assert last["n"] == 39  # newest events are always in the live file
