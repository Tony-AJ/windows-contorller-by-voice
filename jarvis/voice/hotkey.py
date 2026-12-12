"""Global push-to-talk hotkey (default Ctrl+Alt+J) via Win32 RegisterHotKey: no extra dependency, no key logging.

The wake word misses some voices; a hotkey always works.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

MODIFIERS = {"ctrl": 0x0002, "alt": 0x0001, "shift": 0x0004, "win": 0x0008}
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012


def parse(combo: str) -> tuple[int, int]:
    """ "ctrl+alt+j" -> (modifier flags, virtual-key code)."""
    parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
    if not parts:
        raise ValueError("empty hotkey")
    *mods, key = parts
    flags = MOD_NOREPEAT
    for m in mods:
        if m not in MODIFIERS:
            raise ValueError(f"unknown modifier {m!r} in hotkey {combo!r}")
        flags |= MODIFIERS[m]
    if len(key) == 1 and key.isalnum():
        vk = ord(key.upper())
    elif key.startswith("f") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        vk = 0x70 + int(key[1:]) - 1
    elif key == "space":
        vk = 0x20
    else:
        raise ValueError(f"unsupported key {key!r} in hotkey {combo!r}")
    if not mods and not key.startswith("f"):
        raise ValueError("a letter hotkey needs a modifier (e.g. ctrl+alt+j)")
    return flags, vk


class Hotkey:
    def __init__(self, combo: str, on_press: Callable[[], None]):
        self.combo = combo
        self.flags, self.vk = parse(combo)
        self.on_press = on_press
        self._thread_id = 0
        self._ready = threading.Event()
        self.error: str | None = None

    def start(self) -> Hotkey:
        threading.Thread(target=self._loop, name="hotkey", daemon=True).start()
        self._ready.wait(2.0)
        return self

    def _loop(self) -> None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        self._thread_id = ctypes.windll.kernel32.GetCurrentThreadId()
        if not user32.RegisterHotKey(None, 1, self.flags, self.vk):
            self.error = f"{self.combo} is already used by another program"
            self._ready.set()
            return
        self._ready.set()
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    self.on_press()
        finally:
            user32.UnregisterHotKey(None, 1)

    def stop(self) -> None:
        if self._thread_id:
            import ctypes

            ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
