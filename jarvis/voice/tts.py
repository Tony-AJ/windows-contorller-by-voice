"""Text to speech with the built-in Windows voices (SAPI): no download, interruptible.

SAPI is a COM object bound to the thread that created it, so one worker thread owns
it and everything else talks to that thread through a queue. `stop()` cuts speech off
mid-sentence (barge-in).
"""

from __future__ import annotations

import queue
import re
import threading
from collections import deque

SVSF_ASYNC = 1
SVSF_PURGE = 2
MAX_SPOKEN_CHARS = 400


def speakable(text: str) -> str:
    """What is worth saying aloud: no markdown, no long paths or URLs, at most a few sentences."""
    t = re.sub(r"[*_`#>\[\]]", "", text)
    t = re.sub(r"https?://\S+", "a link", t)
    t = re.sub(r"[A-Za-z]:\\[^\s,;]+", lambda m: m.group(0).rsplit("\\", 1)[-1], t)  # path -> file name
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > MAX_SPOKEN_CHARS:
        cut = t[:MAX_SPOKEN_CHARS]
        end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
        t = cut[: end + 1] if end > 80 else cut.rsplit(" ", 1)[0] + "..."
    return t


class SapiTTS:
    def __init__(self, voice_hint: str = "", rate: int = 1):
        self.voice_hint = voice_hint.lower()
        self.rate = rate
        self._q: queue.Queue = queue.Queue()
        self._speaking = threading.Event()
        self._ready = threading.Event()
        self._error: Exception | None = None
        self._thread = threading.Thread(target=self._worker, name="tts", daemon=True)
        self._thread.start()
        self._ready.wait(10)
        if self._error:
            raise self._error

    @property
    def speaking(self) -> bool:
        return self._speaking.is_set()

    def say(self, text: str, block: bool = False) -> None:
        text = speakable(text)
        if not text:
            return
        done = threading.Event()
        self._speaking.set()  # set now so callers see "speaking" before the worker picks it up
        self._q.put(("say", text, done))
        if block:
            done.wait(120)

    def stop(self) -> None:
        # drop queued sentences, then interrupt the current one
        while True:
            try:
                item = self._q.get_nowait()
            except queue.Empty:
                break
            if item[0] == "say":
                item[2].set()
        self._q.put(("stop", None, None))

    def close(self) -> None:
        self._q.put(("quit", None, None))

    # ------------------------------------------------------------------ worker
    def _worker(self) -> None:
        try:
            import pythoncom
            import win32com.client

            pythoncom.CoInitialize()
            voice = win32com.client.Dispatch("SAPI.SpVoice")
            voices = voice.GetVoices()
            for i in range(voices.Count):
                if self.voice_hint and self.voice_hint in voices.Item(i).GetDescription().lower():
                    voice.Voice = voices.Item(i)
                    break
            voice.Rate = self.rate
        except Exception as exc:  # no SAPI: surface it to the constructor
            self._error = exc
            self._ready.set()
            return
        self._ready.set()
        pending: deque = deque()  # (text, done-event) waiting to be spoken, in order

        def flush() -> None:
            while pending:
                pending.popleft()[1].set()

        while True:
            if not pending:
                if self._q.empty():
                    self._speaking.clear()
                kind, text, done = self._q.get()
                if kind == "quit":
                    return
                if kind == "stop":
                    voice.Speak("", SVSF_ASYNC | SVSF_PURGE)
                else:
                    pending.append((text, done))
                continue
            text, done = pending.popleft()
            voice.Speak(text, SVSF_ASYNC)
            outcome = self._play(voice, pending)
            done.set()
            if outcome != "done":
                flush()
                if outcome == "quit":
                    return

    def _play(self, voice, pending: deque) -> str:
        """Wait for the current sentence; queue new ones; return done, stop or quit."""
        while not voice.WaitUntilDone(40):
            while True:
                try:
                    kind, text, done = self._q.get_nowait()
                except queue.Empty:
                    break
                if kind == "say":
                    pending.append((text, done))
                    continue
                voice.Speak("", SVSF_ASYNC | SVSF_PURGE)
                return kind
        return "done"


class NullTTS:
    """Prints instead of speaking (tests, --no-speech)."""

    speaking = False

    def __init__(self, sink=print):
        self.sink = sink
        self.said: list[str] = []

    def say(self, text: str, block: bool = False) -> None:
        text = speakable(text)
        if text:
            self.said.append(text)
            self.sink(f"(speak) {text}")

    def stop(self) -> None:
        pass

    def close(self) -> None:
        pass
