import sys
from pathlib import Path

import pytest

from jarvis.llm.providers import MockProvider, UsageMeter
from jarvis.orchestrator.agent_loop import Agent, Limits
from jarvis.orchestrator.undo import UndoJournal
from jarvis.tools.apps import App, AppIndex, CloseApp
from jarvis.tools.base import RiskTier, ToolError
from jarvis.tools.devices import Brightness, OpenUrl, Volume
from jarvis.tools.files import CreateFolder, DeletePath, MovePath, OpenPath
from jarvis.tools.registry import default_registry
from jarvis.tools.winutil import known_folder, path_tier, resolve_path

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


# ------------------------------------------------------------------ paths


def test_resolve_aliases_and_rejects_relative():
    assert resolve_path("downloads/x.pdf") == known_folder("downloads") / "x.pdf"
    assert resolve_path("Desktop") == known_folder("desktop")
    with pytest.raises(ToolError):
        resolve_path("some/relative.txt")


@windows_only
def test_protected_paths_are_system_tier():
    assert path_tier(Path("C:/Windows/System32/x.dll").resolve()) == RiskTier.SYSTEM
    assert path_tier(Path("C:/").resolve()) == RiskTier.SYSTEM
    assert path_tier(Path("C:/Program Files/App").resolve()) == RiskTier.SYSTEM
    assert path_tier(known_folder("documents") / "a.txt") == RiskTier.READ


@windows_only
def test_file_tool_tiers():
    assert DeletePath().risk_for({"path": "C:/Windows/notepad.exe"}) == RiskTier.SYSTEM
    assert MovePath().risk_for({"source": "desktop/a", "destination": "C:/Program Files/a"}) == RiskTier.SYSTEM
    assert OpenPath().risk_for({"path": "downloads/setup.exe"}) == RiskTier.DESTRUCTIVE
    assert OpenPath().risk_for({"path": "downloads/report.pdf"}) == RiskTier.REVERSIBLE


# ------------------------------------------------------------------ files


def test_create_move_undo(tmp_path):
    folder = tmp_path / "new"
    res = CreateFolder().run({"path": str(folder)})
    assert folder.is_dir() and res.undo
    assert CreateFolder().undo(res.undo).ok and not folder.exists()

    src = tmp_path / "a.txt"
    src.write_text("hi")
    res = MovePath().run({"source": str(src), "destination": str(tmp_path / "b.txt")})
    assert (tmp_path / "b.txt").exists() and not src.exists()
    assert MovePath().undo(res.undo).ok and src.exists()


def test_move_never_overwrites(tmp_path):
    (tmp_path / "a.txt").write_text("a")
    (tmp_path / "b.txt").write_text("b")
    with pytest.raises(ToolError):
        MovePath().run({"source": str(tmp_path / "a.txt"), "destination": str(tmp_path / "b.txt")})
    assert (tmp_path / "b.txt").read_text() == "b"


def test_move_into_existing_folder(tmp_path):
    (tmp_path / "a.txt").write_text("a")
    (tmp_path / "dest").mkdir()
    MovePath().run({"source": str(tmp_path / "a.txt"), "destination": str(tmp_path / "dest")})
    assert (tmp_path / "dest" / "a.txt").exists()


def test_delete_uses_recycle_bin(tmp_path, monkeypatch):
    sent = []
    import send2trash

    monkeypatch.setattr(send2trash, "send2trash", lambda p: sent.append(p))
    f = tmp_path / "x.txt"
    f.write_text("x")
    assert DeletePath().run({"path": str(f)}).ok
    assert sent == [str(f)]


# ------------------------------------------------------------------- apps


def fake_index():
    apps = [App("Notepad", "notepad"), App("Visual Studio Code", "code"), App("Google Chrome", "chrome"),
            App("Microsoft Teams", "teams1"), App("Microsoft Teams (work)", "teams2")]  # fmt: skip
    return AppIndex(loader=lambda: apps)


def test_app_matching():
    idx = fake_index()
    assert idx.resolve("notepad").app_id == "notepad"
    assert idx.resolve("chrome").app_id == "chrome"
    assert idx.resolve("visual studio").app_id == "code"
    with pytest.raises(ToolError):
        idx.resolve("zzzz-nothing")


def test_app_exact_name_wins_over_tie():
    assert fake_index().resolve("Microsoft Teams").app_id == "teams1"


def test_force_close_is_destructive():
    assert CloseApp().risk_for({"name": "chrome"}) == RiskTier.REVERSIBLE
    assert CloseApp().risk_for({"name": "chrome", "force": True}) == RiskTier.DESTRUCTIVE


# ---------------------------------------------------------------- devices


def test_get_is_read_change_is_reversible():
    assert Volume().risk_for({"action": "get"}) == RiskTier.READ
    assert Volume().risk_for({"action": "set", "level": 5}) == RiskTier.REVERSIBLE
    assert Brightness().risk_for({"action": "up"}) == RiskTier.REVERSIBLE


@pytest.mark.parametrize("url", ["file:///C:/Windows", "javascript:alert(1)", "ms-settings:", "ftp://x.org"])
def test_open_url_rejects_non_web(url, monkeypatch):
    import webbrowser

    monkeypatch.setattr(webbrowser, "open", lambda u: pytest.fail("opened " + u))
    with pytest.raises(ToolError):
        OpenUrl().run({"url": url})


# ------------------------------------------------------------- powershell


@windows_only
@pytest.mark.parametrize(
    "command, tier",
    [
        ("Get-Process | Sort-Object CPU -Descending | Select-Object -First 3", RiskTier.READ),
        ("ls ~/Downloads", RiskTier.READ),
        ("gci | % { $_.Name }", RiskTier.READ),
        ("(Get-Date).ToString('t')", RiskTier.READ),
        ("Remove-Item foo.txt", RiskTier.DESTRUCTIVE),
        ("Get-ChildItem | ForEach-Object { Remove-Item $_ }", RiskTier.DESTRUCTIVE),
        ("Get-Process > out.txt", RiskTier.DESTRUCTIVE),
        ("'x' > out.txt", RiskTier.DESTRUCTIVE),
        ("sc foo.txt hi", RiskTier.DESTRUCTIVE),
        ("[IO.File]::Delete('x')", RiskTier.DESTRUCTIVE),
        ("Invoke-WebRequest http://example.com", RiskTier.DESTRUCTIVE),
        ("iex 'calc'", RiskTier.SYSTEM),
        ("& $x", RiskTier.SYSTEM),
        ("Stop-Computer", RiskTier.SYSTEM),
        ("reg delete HKCU\\x", RiskTier.SYSTEM),
        ("Get-ItemProperty HKLM:\\Software", RiskTier.SYSTEM),
        ("powershell -enc ZQBjAGgAbwA=", RiskTier.SYSTEM),
        ("Start-Process notepad -Verb RunAs", RiskTier.SYSTEM),
        ("Get-Content (", RiskTier.SYSTEM),
    ],
)
def test_powershell_classification(command, tier):
    from jarvis.tools.powershell import classify

    assert classify(command)[0] == tier, classify(command)


# ------------------------------------------------------------------- undo


def test_undo_last_through_agent(tmp_path):
    journal = UndoJournal(tmp_path / "undo.jsonl")
    folder = tmp_path / "made"
    script = [
        {"tool_calls": [{"name": "create_folder", "arguments": {"path": str(folder)}}]},
        "Created.",
    ]
    registry = default_registry(journal)
    Agent(MockProvider(script, meter=UsageMeter()), registry, journal=journal, limits=Limits(4)).run("make it")
    assert folder.is_dir() and len(journal.entries) == 1
    assert UndoJournal(tmp_path / "undo.jsonl").entries[0].tool == "create_folder"  # persisted

    undo_script = [{"tool_calls": [{"name": "undo_last", "arguments": {}}]}, "Undone."]
    Agent(MockProvider(undo_script, meter=UsageMeter()), registry, journal=journal, limits=Limits(4)).run("undo")
    assert not folder.exists() and journal.entries == []


def test_registry_has_phase1_tools():
    names = set(default_registry().names())
    assert {"open_app", "close_app", "volume", "brightness", "window_action", "run_powershell", "undo_last"} <= names
    assert len(names) >= 20
