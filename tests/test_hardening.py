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
