"""System tray icon: shows the listening state; menu to pause listening or quit."""

from __future__ import annotations

from collections.abc import Callable

from jarvis.voice.assistant import State

COLORS = {
    State.IDLE: (90, 90, 100),
    State.LISTENING: (40, 160, 255),
    State.BUSY: (255, 170, 0),
    State.CONFIRMING: (230, 60, 60),
    "paused": (60, 60, 60),
}
TITLES = {
    State.IDLE: "Jarvis: say 'Hey Jarvis'",
    State.LISTENING: "Jarvis: listening",
    State.BUSY: "Jarvis: working",
    State.CONFIRMING: "Jarvis: waiting for yes or no",
    "paused": "Jarvis: paused",
}


def _image(color):
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((6, 6, 58, 58), fill=color + (255,), outline=(255, 255, 255, 255), width=3)
    draw.ellipse((26, 26, 38, 38), fill=(255, 255, 255, 255))
    return img


class Tray:
    def __init__(self, on_pause: Callable[[bool], None], on_quit: Callable[[], None]):
        import pystray

        self._paused = False
        self._on_pause = on_pause
        self._on_quit = on_quit
        self._images = {key: _image(color) for key, color in COLORS.items()}
        menu = pystray.Menu(
            pystray.MenuItem("Pause listening", self._toggle, checked=lambda item: self._paused),
            pystray.MenuItem("Settings...", self._settings),
            pystray.MenuItem("Quit Jarvis", self._quit),
        )
        self.icon = pystray.Icon("jarvis", self._images[State.IDLE], TITLES[State.IDLE], menu)

    def start(self) -> Tray:
        self.icon.run_detached()
        return self

    def show(self, state: State) -> None:
        key = "paused" if self._paused else state
        self.icon.icon = self._images[key]
        self.icon.title = TITLES[key]

    def _settings(self, icon, item) -> None:
        import subprocess

        from jarvis.startup import launcher

        # its own process: tkinter and the tray each want their own main loop
        subprocess.Popen(f"{launcher()} --settings")

    def _toggle(self, icon, item) -> None:
        self._paused = not self._paused
        self._on_pause(self._paused)
        self.show(State.IDLE)

    def _quit(self, icon, item) -> None:
        self._on_quit()
        icon.stop()

    def stop(self) -> None:
        self.icon.stop()
