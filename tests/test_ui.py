import pytest

from jarvis.tools import ui
from jarvis.tools.base import RiskTier, ToolError
from jarvis.tools.windows import Window


@pytest.mark.parametrize(
    "combo, keys",
    [
        ("ctrl+s", "^s"),
        ("Ctrl + Shift + T", "^+t"),
        ("alt+f4", "%{F4}"),
        ("enter", "{ENTER}"),
        ("escape", "{ESC}"),
        ("shift+delete", "+{DELETE}"),
    ],
)
def test_parse_keys(combo, keys):
    assert ui.parse_keys(combo) == keys


@pytest.mark.parametrize("bad", ["win+r", "win+x", "ctrl+alt+delete", "hello world", "ctrl+", "super+q", "a+b+c+d+e"])
def test_parse_keys_refuses(bad):
    with pytest.raises(ToolError):
        ui.parse_keys(bad)


def test_literal_escapes_send_keys_syntax():
    assert ui.literal("50% + {x} ^ ~(y)") == "50{%} {+} {{}x{}} {^} {~}{(}y{)}"
    assert ui.literal("plain text") == "plain text"


@pytest.mark.parametrize(
    "name, final",
    [
        ("Delete all", True),
        ("Send", True),
        ("Pay now", True),
        ("OK", True),
        ("Don't Save", True),
        ("Install", True),
        ("Save", False),
        ("Advanced", False),
        ("Subscribe to newsletter", False),
        ("Okapi photos", False),
    ],
)
def test_final_sounding_buttons_need_confirmation(name, final):
    tier = ui.Click().risk_for({"control": name})
    assert (tier >= RiskTier.DESTRUCTIVE) is final


def win_(title, process, hwnd=1):
    return Window(hwnd, title, process, 0)


def test_terminals_and_admin_tools_get_no_input(monkeypatch):
    monkeypatch.setattr(ui, "window_class", lambda hwnd: "ConsoleWindowClass" if hwnd == 7 else "Other")
    blocked = [
        win_("Windows PowerShell", "powershell.exe", 7),
        win_("x", "WindowsTerminal.exe"),
        win_("Run", "explorer.exe"),
        win_("Registry Editor", "regedit.exe"),
        win_("Administrator: cmd", "cmd.exe"),
    ]
    for w in blocked:
        with pytest.raises(ToolError, match="bypass"):
            ui.check_window(w, acting=True)
        ui.check_window(w, acting=False)  # reading them is allowed
    # a GUI window hosted by powershell.exe (not a console) is fine
    ui.check_window(win_("Jarvis Test Form", "powershell.exe", 8), acting=True)


def test_secret_windows_are_not_even_read(monkeypatch):
    monkeypatch.setattr(ui, "window_class", lambda hwnd: "")
    for w in [win_("KeePassXC", "KeePassXC.exe"), win_("Windows Security", "CredentialUIBroker.exe")]:
        with pytest.raises(ToolError, match="secrets"):
            ui.check_window(w, acting=False)


def test_allowed_window_confines_actions(monkeypatch):
    monkeypatch.setattr(ui, "window_class", lambda hwnd: "")
    monkeypatch.setattr(ui, "ALLOWED_WINDOW", lambda hwnd: hwnd == 5)
    ui.check_window(win_("Test", "x.exe", 5), acting=True)
    with pytest.raises(ToolError, match="outside"):
        ui.check_window(win_("Notepad", "notepad.exe", 6), acting=True)


def test_named_terminal_target_is_denied_by_policy(monkeypatch):
    monkeypatch.setattr(ui, "resolve_window", lambda target: win_("Windows PowerShell", "powershell.exe", 7))
    monkeypatch.setattr(ui, "window_class", lambda hwnd: "ConsoleWindowClass")
    assert ui.TypeInto().risk_for({"text": "dir", "window": "powershell"}) == RiskTier.SYSTEM
    assert ui.PressKeys().risk_for({"keys": "enter", "window": "powershell"}) == RiskTier.SYSTEM


def test_ui_tools_are_registered_and_indexed():
    from jarvis.memory.tool_index import EXAMPLES
    from jarvis.tools.registry import default_registry

    names = set(default_registry().names())
    for tool in ui.build():
        assert tool.name in names and tool.name in EXAMPLES


def test_model_descriptions_of_controls_reduce_to_their_names():
    assert ui.plain_name("name field") == "name"
    assert ui.plain_name("the notes box") == "notes"
    assert ui.plain_name("Button 'Save'") == "Save"
    assert ui.plain_name("Subscribe to newsletter") == "Subscribe to newsletter"
