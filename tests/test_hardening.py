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


def test_local_only_uses_only_ollama():
    from jarvis.config import Settings
    from jarvis.llm.providers import from_settings

    s = Settings(
        llm_provider="groq",
        llm_model="openai/gpt-oss-120b",
        llm_fallback_provider="groq,ollama",
        llm_fallback_model="openai/gpt-oss-20b,llama3.2:latest",
        ollama_base_url="http://localhost:11434",
        local_only=True,
    )
    provider = from_settings(s)
    assert (provider.name, provider.model) == ("ollama", "llama3.2:latest")


def test_confirm_from_can_only_be_stricter():
    from jarvis.orchestrator.policy import Decision, Policy
    from jarvis.tools.base import RiskTier

    strict = Policy.from_setting("reversible")
    assert strict.decide(RiskTier.REVERSIBLE) is Decision.CONFIRM
    assert strict.decide(RiskTier.READ) is Decision.ALLOW
    for loose in ("read", "never", "system", ""):
        p = Policy.from_setting(loose)
        assert p.decide(RiskTier.DESTRUCTIVE) is Decision.CONFIRM and p.decide(RiskTier.SYSTEM) is Decision.DENY


def test_supervise_restarts_then_gives_up(tmp_path):
    import pytest

    from jarvis.crash import supervise

    log = tmp_path / "crash.log"
    runs, restarts = [], []

    def flaky():
        runs.append(1)
        if len(runs) < 3:
            raise OSError("microphone unplugged")

    assert supervise(flaky, lambda: restarts.append(1), log, say=lambda s: None) == 2
    assert len(restarts) == 2 and log.read_text(encoding="utf-8").count("=== ") == 2

    def always():
        raise RuntimeError("bug")

    with pytest.raises(RuntimeError):
        supervise(always, lambda: None, log, max_restarts=3, say=lambda s: None, clock=lambda: 0.0)


def test_crash_record_never_raises(tmp_path):
    from jarvis.crash import record

    record(tmp_path / "x" / "crash.log", ValueError("boom"))
    assert "ValueError: boom" in (tmp_path / "x" / "crash.log").read_text(encoding="utf-8")
