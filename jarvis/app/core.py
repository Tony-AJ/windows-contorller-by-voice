"""The app's engine: one Session for typed and spoken requests, prompts answered in the window, voice in the background.

The window (jarvis/app/window.py) only shows events and passes clicks back; everything that decides lives here, so
it is tested without a window. Typed requests are confirmed in the window; spoken ones aloud, as in `jarvis --voice`.
See docs/adr/0016.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from jarvis.config import Settings

Emit = Callable[[dict[str, Any]], None]


class _Source(threading.local):
    kind = "typed"  # "voice" while a spoken request is being handled on this thread


SOURCE = _Source()


class Prompts:
    """Questions shown in the window. `ask` blocks the asking thread until the window answers (or time runs out)."""

    def __init__(self, emit: Emit):
        self.emit = emit
        self.on_answer = None  # (kind, value) for the app log; passwords are never logged
        self._pending: dict[str, list[Any]] = {}
        self._lock = threading.Lock()

    def ask(self, kind: str, timeout: float = 120.0, **payload: Any) -> str | None:
        pid = uuid.uuid4().hex[:12]
        done = threading.Event()
        with self._lock:
            self._pending[pid] = [done, None, kind]
        self.emit({"type": "prompt", "id": pid, "kind": kind, **payload})
        answered = done.wait(timeout)
        with self._lock:
            value = self._pending.pop(pid, [None, None, None])[1]
        self.emit({"type": "prompt_done", "id": pid})
        return value if answered else None

    def answer(self, pid: str, value: str) -> bool:
        with self._lock:
            slot = self._pending.get(pid)
            if slot is None:
                return False
            slot[1] = value
            slot[0].set()
        if self.on_answer is not None:
            self.on_answer(slot[2], "(hidden)" if slot[2] == "password" else value)
        return True

    def open_ids(self) -> list[str]:
        with self._lock:
            return list(self._pending)

    def cancel_all(self) -> None:
        for pid in self.open_ids():
            self.answer(pid, "cancel")


class MicRecorder:
    """Start/stop recording from the window's buttons (the admin digits when a request was typed)."""

    def __init__(self, rate: int = 16000):
        self.rate = rate
        self._stream = None
        self._chunks: list[np.ndarray] = []

    def start(self) -> None:
        import sounddevice as sd

        self.stop()
        self._chunks = []
        self._stream = sd.InputStream(samplerate=self.rate, channels=1, dtype="float32",
                                      callback=lambda data, *_: self._chunks.append(data[:, 0].copy()))  # fmt: skip
        self._stream.start()

    def stop(self) -> np.ndarray:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None
        return np.concatenate(self._chunks) if self._chunks else np.zeros(0, dtype=np.float32)


class Dispatch:
    """One confirmer and one admin approver for the Session: spoken requests are answered by voice, typed ones in the
    window. A request that came by voice while voice is not running is refused rather than guessed."""

    def __init__(self, ui_confirm, ui_admin):
        self.ui_confirm = ui_confirm
        self.ui_admin = ui_admin
        self.voice_confirm = None
        self.voice_admin = None
        self.last_reason: str | None = None

    def confirm(self, description: str, tier) -> bool:
        if SOURCE.kind == "voice":
            return bool(self.voice_confirm and self.voice_confirm(description, tier))
        return bool(self.ui_confirm(description, tier))

    def admin(self, description: str) -> bool:
        approver = self.voice_admin if SOURCE.kind == "voice" else self.ui_admin
        if approver is None:
            self.last_reason = "no admin check available for this request"
            return False
        ok = bool(approver(description))
        self.last_reason = getattr(approver, "last_reason", None)
        return ok


def model_label(settings: Settings) -> str:
    """"gpt-oss-120b (Groq)" rather than "groq/openai/gpt-oss-120b"."""
    provider = "Ollama" if settings.local_only else (settings.llm_provider or "?").capitalize()
    model = (settings.llm_model or "default").rsplit("/", 1)[-1]
    if settings.local_only:
        return "local model (Ollama)"
    return f"{model} ({provider})"


def _summary(result: Any) -> list[dict[str, Any]]:
    out = []
    for call in getattr(result, "tool_calls", []) or []:
        out.append({"tool": call.get("tool", "?"), "ok": bool(call.get("ok")), "decision": call.get("decision", "")})
    return out


class AppCore:
    def __init__(self, settings: Settings, emit: Emit, voice: bool = True, session_factory=None, voice_factory=None):
        self.settings = settings
        self._emit_raw = emit
        self.want_voice = voice
        self.prompts = Prompts(self.emit)
        self.prompts.on_answer = lambda kind, value: self.log(f"prompt {kind} answered {value!r}")
        self.recorder = MicRecorder()
        self.messages: deque[dict[str, Any]] = deque(maxlen=200)
        self.state = "starting"
        self.voice = None
        self.session = None
        self.error: str | None = None
        self.turn_lock = threading.Lock()
        self.dispatch = Dispatch(self._ui_confirm, self._build_ui_admin())
        self._session_factory = session_factory or self._default_session
        self._voice_factory = voice_factory or self._default_voice
        self._log_path = Path(settings.data_dir) / "app.log"

    # ---- events ---------------------------------------------------------------------------------------------
    def emit(self, event: dict[str, Any]) -> None:
        try:
            self._emit_raw(event)
        except Exception:  # a closed window must not break a turn
            pass

    def log(self, line: str) -> None:
        text = str(line).rstrip()
        try:
            self._log_path.parent.mkdir(parents=True, exist_ok=True)
            with self._log_path.open("a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")
        except OSError:
            pass
        if text.strip().startswith("admin:"):
            self.emit({"type": "note", "text": text.strip()[len("admin:") :].strip()})

    def set_state(self, state: str) -> None:
        self.state = state
        self.emit({"type": "state", "state": state})

    def _voice_state(self, state) -> None:
        if self.voice is not None and self.voice.assistant.paused:
            self.set_state("paused")
        else:
            self.set_state(getattr(state, "value", str(state)))

    def snapshot(self) -> dict[str, Any]:
        """Everything the window needs when it (re)loads."""
        data = Path(self.settings.data_dir)
        return {
            "state": self.state,
            "messages": list(self.messages),
            "voice": self.voice is not None,
            "paused": bool(self.voice and self.voice.assistant.paused),
            "error": self.error,
            "model": model_label(self.settings),
            "local_only": bool(self.settings.local_only),
            "voiceprint": (data / "voice" / "voiceprint.npz").exists(),
            "password": (data / "admin" / "password.json").exists(),
            "hotkey": self.settings.hotkey or "",
            "prompts": self.prompts.open_ids(),
        }

    def _add_message(self, role: str, text: str, via: str, **extra: Any) -> None:
        message = {"role": role, "text": text, "via": via, "at": time.strftime("%H:%M"), **extra}
        self.messages.append(message)
        self.emit({"type": "message", **message})

    # ---- start-up -----------------------------------------------------------------------------------------
    def start(self) -> None:
        threading.Thread(target=self._start, name="jarvis-start", daemon=True).start()

    def _start(self) -> None:
        try:
            self.session = self._session_factory()
        except Exception as exc:
            self.error = f"Jarvis could not start: {exc}"
            self.log(self.error)
            self.emit({"type": "error", "text": self.error})
            self.set_state("offline")
            return
        self.set_state("idle")
        if self.want_voice:
            self.start_voice()

    def _default_session(self):
        from jarvis.cli import build_session

        return build_session(self.settings, confirmer=self.dispatch.confirm, admin_approver=self.dispatch.admin)

    def _default_voice(self):
        from jarvis.voice.runtime import VoiceRuntime

        def attach(confirmer, admin):
            self.dispatch.voice_confirm = confirmer
            self.dispatch.voice_admin = admin
            return self.session

        return VoiceRuntime(self.settings, attach, log=self.log, wrap_handle=self._wrap_voice,
                            on_state=self._voice_state)  # fmt: skip

    def start_voice(self) -> None:
        def run() -> None:
            try:
                self.voice = self._voice_factory()
                self.emit({"type": "voice", "on": True})
                self._voice_state(self.voice.assistant.state)
                self.voice.run()
            except Exception as exc:
                self.log(f"voice stopped: {type(exc).__name__}: {exc}")
                self.emit({"type": "note", "text": f"Voice is off: {exc}. You can still type."})
            finally:
                self.voice = None
                self.emit({"type": "voice", "on": False})
                if self.state != "offline":
                    self.set_state("idle")

        threading.Thread(target=run, name="jarvis-voice", daemon=True).start()

    def set_paused(self, paused: bool) -> None:
        if self.voice is not None:
            self.voice.set_paused(paused)
            self.set_state("paused" if paused else "idle")

    def stop(self) -> None:
        self.prompts.cancel_all()
        self.recorder.stop()
        if self.voice is not None:
            self.voice.stop()

    # ---- turns --------------------------------------------------------------------------------------------
    def send(self, text: str) -> bool:
        text = (text or "").strip()
        if not text or self.session is None:
            return False
        threading.Thread(target=self._typed_turn, args=(text,), name="jarvis-turn", daemon=True).start()
        return True

    def _typed_turn(self, text: str) -> None:
        SOURCE.kind = "typed"
        self._add_message("user", text, "typed")
        with self.turn_lock:
            self.set_state("busy")
            started = time.perf_counter()
            try:
                result = self.session.handle(text)
                ms = round((time.perf_counter() - started) * 1000)
                self._add_message("jarvis", result.answer, "typed", actions=_summary(result), ms=ms)
            except Exception as exc:
                self.log(f"turn failed: {type(exc).__name__}: {exc}")
                self._add_message("jarvis", f"That failed: {exc}", "typed", actions=[], error=True)
            finally:
                self.set_state("paused" if self.voice and self.voice.assistant.paused else "idle")

    def _wrap_voice(self, handle):
        def voice_turn(text: str):
            SOURCE.kind = "voice"
            self._add_message("user", text, "voice")
            with self.turn_lock:
                started = time.perf_counter()
                result = handle(text)
                ms = round((time.perf_counter() - started) * 1000)
            self._add_message("jarvis", result.answer, "voice", actions=_summary(result), ms=ms)
            return result

        return voice_turn

    # ---- window prompts -----------------------------------------------------------------------------------
    def _ui_confirm(self, description: str, tier) -> bool:
        return self.prompts.ask("confirm", text=description, tier=getattr(tier, "name", str(tier)).lower()) == "yes"

    def _build_ui_admin(self):
        from jarvis.security.admin_gate import AdminApprover, AdminGate

        notes = {"last": ""}

        def out(text: str) -> None:
            notes["last"] = text
            self.emit({"type": "note", "text": text})

        def record():
            answer = self.prompts.ask("record", timeout=180, text=notes["last"])
            audio = self.recorder.stop()
            return audio if answer == "done" else np.zeros(0, dtype=np.float32)

        def ask_password(prompt: str) -> str:
            return self.prompts.ask("password", timeout=180, text="Type your admin password") or ""

        def confirm(description: str) -> bool:
            return self.prompts.ask("admin", text=description) == "yes"

        gate = AdminGate(self.settings.data_dir, recorder=record, ask_password=ask_password, out=out)
        return AdminApprover(gate, confirm, out)

    def answer(self, pid: str, value: str) -> bool:
        return self.prompts.answer(pid, value)

    def record_start(self) -> bool:
        try:
            self.recorder.start()
            return True
        except Exception as exc:
            self.emit({"type": "note", "text": f"The microphone could not start: {exc}"})
            return False
