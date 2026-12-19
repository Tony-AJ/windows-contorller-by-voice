"""`jarvis --app`: the Jarvis window (pywebview on Edge WebView2), the tray icon, and one running copy at a time.

Closing the window hides it; Jarvis keeps listening in the tray until Quit. Opening Jarvis again (Start menu, desktop
shortcut) brings the running window back instead of starting a second copy. See docs/adr/0016.
"""

from __future__ import annotations

import ctypes
import json
import secrets
import socket
import subprocess
import threading
from pathlib import Path
from typing import Any

from jarvis.app.core import AppCore
from jarvis.config import Settings

UI_FILE = Path(__file__).with_name("ui.html")
ICON_FILE = Path(__file__).with_name("jarvis.ico")
APP_ID = "Jarvis.Desktop"
MUTEX_NAME = "Local\\JarvisDesktopApp"
ERROR_ALREADY_EXISTS = 183


class Api:
    """What the page may call (window.pywebview.api.*). Only these methods: attributes stay private."""

    def __init__(self, core: AppCore, shell: AppShell):
        self._core = core
        self._shell = shell

    def ready(self) -> dict[str, Any]:
        return self._core.snapshot()

    def send(self, text: str) -> bool:
        return self._core.send(str(text)[:2000])

    def answer(self, prompt_id: str, value: str) -> bool:
        return self._core.answer(str(prompt_id), str(value)[:200])

    def record_start(self) -> bool:
        return self._core.record_start()

    def set_paused(self, paused: bool) -> None:
        self._core.set_paused(bool(paused))
        self._shell.sync_tray()

    def open_settings(self) -> None:
        self._shell.open_settings()

    def attention(self) -> None:
        if self.window is None:
            return
        self.window.show()
        flash_window("Jarvis")

    def hide(self) -> None:
        self._shell.hide()

    def quit(self) -> None:
        self._shell.quit()


class SingleInstance:
    """A named mutex says whether Jarvis already runs; a localhost socket lets a second launch say "show"."""

    def __init__(self, data_dir: Path):
        self.port_file = Path(data_dir) / "app.port"
        self._mutex = None
        self._server: socket.socket | None = None
        self._token = secrets.token_hex(16)

    def acquire(self) -> bool:
        kernel32 = ctypes.windll.kernel32
        self._mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
        return kernel32.GetLastError() != ERROR_ALREADY_EXISTS

    def ask_running_to_show(self) -> bool:
        try:
            info = json.loads(self.port_file.read_text("utf-8"))
            with socket.create_connection(("127.0.0.1", int(info["port"])), timeout=2) as conn:
                conn.sendall(f"{info['token']} show\n".encode())
            return True
        except (OSError, ValueError, KeyError):
            return False

    def listen(self, on_show) -> None:
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(2)
        self._server = server
        self.port_file.parent.mkdir(parents=True, exist_ok=True)
        self.port_file.write_text(json.dumps({"port": server.getsockname()[1], "token": self._token}), "utf-8")

        def serve() -> None:
            while True:
                try:
                    conn, _ = server.accept()
                except OSError:
                    return
                with conn:
                    try:
                        line = conn.recv(200).decode(errors="replace").strip()
                    except OSError:
                        continue
                    if line == f"{self._token} show":  # anything else on the port is ignored
                        on_show()

        threading.Thread(target=serve, name="jarvis-single", daemon=True).start()

    def release(self) -> None:
        if self._server is not None:
            self._server.close()
        try:
            self.port_file.unlink()
        except OSError:
            pass
        if self._mutex:
            ctypes.windll.kernel32.CloseHandle(self._mutex)


class AppShell:
    def __init__(self, settings: Settings, hidden: bool = False, voice: bool = True):
        self.settings = settings
        self.hidden = hidden
        self.window = None
        self.tray = None
        self._quitting = False
        self._loaded = threading.Event()
        self.core = AppCore(settings, self._push, voice=voice)

    # ---- page events ---------------------------------------------------------------------------------------
    def _push(self, event: dict[str, Any]) -> None:
        if event.get("type") in ("state", "voice"):
            self.sync_tray()
        if self.window is None or not self._loaded.is_set():
            return  # the page asks for a snapshot when it loads
        self.window.evaluate_js(f"window.jarvisEvent && window.jarvisEvent({json.dumps(event)})")
        if event.get("type") == "prompt" and event.get("kind") in ("confirm", "admin", "record", "password"):
            self.attention()  # a question needs the owner: show it, flash the taskbar, but never steal the keyboard

    def sync_tray(self) -> None:
        if self.tray is None:
            return
        from jarvis.voice.assistant import State

        paused = bool(self.core.voice and self.core.voice.assistant.paused)
        self.tray.set_paused(paused)
        try:
            self.tray.show(State(self.core.state))
        except ValueError:
            self.tray.show(State.IDLE)

    # ---- window control -------------------------------------------------------------------------------------
    def show(self) -> None:
        if self.window is not None:
            self.window.show()
            self.window.restore()
            self.window.on_top = True
            self.window.on_top = False

    def hide(self) -> None:
        if self.window is not None:
            self.window.hide()

    def open_settings(self) -> None:
        from jarvis.startup import launcher

        subprocess.Popen(f"{launcher()} --settings")  # tkinter wants its own process

    def quit(self) -> None:
        self._quitting = True
        self.core.stop()
        if self.tray is not None:
            self.tray.stop()
        if self.window is not None:
            self.window.destroy()

    def _on_closing(self) -> bool:
        if self._quitting:
            return True
        self.hide()  # the close button keeps Jarvis running in the tray
        return False

    def _on_loaded(self) -> None:
        self._loaded.set()
        set_window_icon("Jarvis")

    def _tray_pause(self, paused: bool) -> None:
        self.core.set_paused(paused)

    # ---- run ----------------------------------------------------------------------------------------------
    def run(self) -> int:
        import webview

        try:  # its own taskbar button, not grouped under Python
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except (AttributeError, OSError):
            pass

        from jarvis.voice.tray import Tray

        self.window = webview.create_window(
            "Jarvis", html=UI_FILE.read_text("utf-8"), js_api=Api(self.core, self), width=1040, height=720,
            min_size=(420, 520), hidden=self.hidden, background_color="#DADDE2", text_select=True,
        )  # fmt: skip
        self.window.events.closing += self._on_closing
        self.window.events.loaded += self._on_loaded
        self.tray = Tray(on_pause=self._tray_pause, on_quit=self.quit, on_open=self.show,
                         on_settings=self.open_settings).start()  # fmt: skip
        self.core.start()
        storage = Path(self.settings.data_dir) / "webview"
        webview.start(gui="edgechromium", private_mode=True, storage_path=str(storage))
        self.core.stop()
        return 0


def set_window_icon(title: str) -> None:
    """Jarvis's own icon in the title bar and taskbar instead of Python's."""
    user32 = ctypes.windll.user32
    hwnd = user32.FindWindowW(None, title)
    if not hwnd or not ICON_FILE.exists():
        return
    image_icon, load_from_file = 1, 0x10
    for which, size in ((0, 16), (1, 32)):  # ICON_SMALL, ICON_BIG
        icon = user32.LoadImageW(None, str(ICON_FILE), image_icon, size, size, load_from_file)
        if icon:
            user32.SendMessageW(hwnd, 0x0080, which, icon)  # WM_SETICON



class _FlashInfo(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("hwnd", ctypes.c_void_p), ("dwFlags", ctypes.c_uint),
                ("uCount", ctypes.c_uint), ("dwTimeout", ctypes.c_uint)]  # fmt: skip


def flash_window(title: str) -> None:
    """Flash the taskbar button until the window is used (FLASHW_ALL | FLASHW_TIMERNOFG)."""
    hwnd = ctypes.windll.user32.FindWindowW(None, title)
    if hwnd:
        info = _FlashInfo(ctypes.sizeof(_FlashInfo), hwnd, 0x3 | 0xC, 0, 0)
        ctypes.windll.user32.FlashWindowEx(ctypes.byref(info))

def run_app(settings: Settings, hidden: bool = False, voice: bool = True) -> int:
    single = SingleInstance(settings.data_dir)
    if not single.acquire():
        if single.ask_running_to_show():
            return 0
        print("Jarvis is already running (see the tray icon).")
        return 1
    shell = AppShell(settings, hidden=hidden, voice=voice)
    single.listen(shell.show)
    try:
        return shell.run()
    finally:
        single.release()
