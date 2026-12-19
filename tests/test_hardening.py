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


def test_settings_file_keeps_comments_and_validates(tmp_path):
    import pytest

    from jarvis.settings_file import current, read_env, update_env

    env = tmp_path / ".env"
    env.write_text(
        "# my settings\nGROQ_API_KEY=fake_key_for_tests_0123456789\nWAKE_THRESHOLD=0.5   # tune me\n", "utf-8"
    )
    assert current(env)["GROQ_API_KEY"] == ""  # never read back into the window
    changed = update_env(env, {"WAKE_THRESHOLD": "0.35", "LOCAL_ONLY": "1", "GROQ_API_KEY": "", "NOTICES": "battery"})
    text = env.read_text("utf-8")
    assert "WAKE_THRESHOLD=0.35   # tune me" in text and text.startswith("# my settings")
    assert read_env(env)["GROQ_API_KEY"] == "fake_key_for_tests_0123456789"  # empty entry kept the key
    assert read_env(env)["LOCAL_ONLY"] == "1" and read_env(env)["NOTICES"] == "battery"
    assert set(changed) == {"WAKE_THRESHOLD", "LOCAL_ONLY", "NOTICES"}
    for bad in ({"WAKE_THRESHOLD": "2"}, {"HOTKEY": "j"}, {"CONFIRM_FROM": "never"}, {"LLM_MODEL": "x\nEVIL=1"},
                {"OLLAMA_BASE_URL": "http://evil"}, {"TTS_RATE": "loud"}):  # fmt: skip
        with pytest.raises(ValueError):
            update_env(env, bad)


def fake_git(outputs):
    from types import SimpleNamespace

    calls = []

    def run(args):
        calls.append(args)
        key = " ".join(args[:3])
        code, out = outputs.get(key, (0, ""))
        return SimpleNamespace(returncode=code, stdout=out, stderr="")

    return run, calls


def test_update_refuses_local_changes():
    from jarvis.update import update

    run, calls = fake_git({"git status --porcelain": (0, " M jarvis/cli.py")})
    assert update(run, say=lambda s: None) == 1
    assert not any(a[:2] == ["git", "pull"] for a in calls)


def test_update_fast_forwards_and_reinstalls():
    from jarvis.update import update

    run, calls = fake_git({"git rev-list --count": (0, "3")})
    said = []
    assert update(run, say=said.append) == 0
    assert ["git", "pull", "--ff-only", "--quiet"] in calls and any("pip" in a for a in calls[-1])
    assert "3 new" in said[-1]


def test_update_noop_when_current():
    from jarvis.update import update

    run, calls = fake_git({"git rev-list --count": (0, "0")})
    assert update(run, say=lambda s: None) == 0 and not any(a[:2] == ["git", "pull"] for a in calls)


def test_credentials_are_hidden_from_every_observation():
    from jarvis.security.untrusted import neutralise, wrap_observation

    key = "gsk_" + "A1b2C3d4E5f6G7h8"  # built at runtime so no key-shaped literal sits in the repo
    text = f"LLM_MODEL=openai/gpt-oss\nGROQ_API_KEY={key}\nseen on screen: {key[:11]}\nThe password field is empty."
    out = wrap_observation("read_screen", text)
    assert key[:8] not in out and "GROQ_API_KEY=[secret hidden]" in out
    assert "LLM_MODEL=openai/gpt-oss" in out and "The password field is empty." in out
    assert neutralise("token: abc123") == "token: [secret hidden]"


def test_local_only_defaults_to_the_local_vision_capable_model():
    from jarvis.config import Settings
    from jarvis.llm.providers import from_settings

    s = Settings(llm_provider="groq", llm_model="openai/gpt-oss-120b", local_only=True)
    provider = from_settings(s)
    assert (provider.name, provider.model) == ("ollama", "gemma4:e2b")
