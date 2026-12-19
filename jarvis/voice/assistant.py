"""The voice loop: wake word, listen, transcribe, act, speak, with barge-in.

Threads:
- the sounddevice callback fills the mic queue;
- the main loop (`run`) reads every frame and drives the state machine, so the wake
  word stays live while Jarvis is thinking or talking (barge-in);
- one worker thread per turn transcribes, runs the session, and speaks the answer.

When the session needs a spoken confirmation, the worker calls `listen_once`, which
hands the next utterance from the main loop to the worker.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

import numpy as np

from jarvis.voice.endpoint import Endpointer

STOP_WORDS = {"stop", "cancel", "never mind", "nevermind", "shut up", "be quiet", "quiet", "enough", "that's all"}


ASK_FOLLOW_UP_S = 8.0


class State(StrEnum):
    IDLE = "idle"  # waiting for the wake word
    LISTENING = "listening"  # recording a request
    BUSY = "busy"  # transcribing / thinking / speaking
    CONFIRMING = "confirming"  # recording a yes/no for the worker


@dataclass
class TurnTiming:
    speech_s: float = 0.0
    stt_ms: float = 0.0
    handle_ms: float = 0.0
    first_audio_ms: float = 0.0  # end of speech to start of the spoken reply
    via: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


class VoiceAssistant:
    def __init__(
        self,
        mic,
        wake,
        endpointer: Endpointer,
        stt,
        tts,
        handle: Callable[[str], Any],
        log: Callable[[str], None] = print,
        on_state: Callable[[State], None] | None = None,
        chime: Callable[[], None] | None = None,
        follow_up_s: float = 0.0,
    ):
        self.mic = mic
        self.wake = wake
        self.endpointer = endpointer
        self.stt = stt
        self.tts = tts
        self.handle = handle  # text -> result with .answer and .via (Session.handle)
        self.log = log
        self.on_state = on_state
        self.chime = chime
        self.follow_up_s = follow_up_s
        self.state = State.IDLE
        self.paused = False
        self._stop = threading.Event()
        self._turn = 0  # increases on barge-in so a stale worker does not speak
        self._confirm_slot: dict[str, Any] = {}
        self._confirm_ready = threading.Event()
        self._follow_until = 0.0
        self._wake_request = threading.Event()
        self.timings: list[TurnTiming] = []

    # ---------------------------------------------------------------- control
    def set_state(self, state: State) -> None:
        self.state = state
        if self.on_state:
            self.on_state(state)

    def shutdown(self) -> None:
        self._stop.set()

    def request_wake(self) -> None:
        """Push-to-talk (hotkey, tray): acts like the wake word on the next audio frame, from any thread."""
        self._wake_request.set()

    def run(self) -> None:
        self.log("Listening for 'Hey Jarvis'. Ctrl+C to quit.")
        self.set_state(State.IDLE)
        while not self._stop.is_set():
            frame = self.mic.read(timeout=0.3)
            if frame is None or self.paused:
                continue
            self.step(frame)

    # ---------------------------------------------------------- state machine
    def step(self, frame: np.ndarray) -> None:
        if self._wake_request.is_set():
            self._wake_request.clear()
            if self.state in (State.IDLE, State.BUSY):
                self._on_wake()
                return
        if self.state in (State.IDLE, State.BUSY):
            woke = self.wake.detect(frame)
            if woke:
                self._on_wake()
                return
            if self.state is State.IDLE and self._follow_until and time.monotonic() < self._follow_until:
                # follow-up window: start listening as soon as speech begins, no wake word
                if self.endpointer.feed(frame) is None and self.endpointer.started:
                    self._follow_until = 0.0
                    self.set_state(State.LISTENING)
                return
            return
        result = self.endpointer.feed(frame)
        if result is None:
            return
        kind, audio = result
        if self.state is State.CONFIRMING:
            self._confirm_slot["audio"] = audio
            self._confirm_ready.set()
            self.set_state(State.BUSY)
            return
        if kind == "timeout":
            self.log("  (heard nothing)")
            self.set_state(State.IDLE)
            return
        self.set_state(State.BUSY)
        self._turn += 1
        threading.Thread(target=self._worker, args=(audio, self._turn), name="turn", daemon=True).start()

    def _on_wake(self) -> None:
        if self.tts.speaking or self.state is State.BUSY:
            self.tts.stop()  # barge-in
            self._turn += 1
            self.log("  (interrupted)")
        if self.chime:
            self.chime()
        self.endpointer.reset()
        self._follow_until = 0.0
        self.set_state(State.LISTENING)

    # ----------------------------------------------------------------- worker
    def _worker(self, audio: np.ndarray, turn: int) -> None:
        timing = TurnTiming(speech_s=round(len(audio) / 16000, 2))
        speech_end = time.perf_counter()
        follow_up = self.follow_up_s
        try:
            text = self.stt.transcribe(audio)
            timing.stt_ms = round((time.perf_counter() - speech_end) * 1000, 1)
            if not text:
                self.log("  (could not make that out)")
                return
            self.log(f"You: {text}")
            if text.lower().strip(" .!?") in STOP_WORDS:
                self.tts.stop()
                return
            started = time.perf_counter()
            result = self.handle(text)
            timing.handle_ms = round((time.perf_counter() - started) * 1000, 1)
            timing.via = getattr(result, "via", "")
            if turn != self._turn:
                return  # interrupted while thinking: stay quiet
            self.log(f"Jarvis: {result.answer}")
            timing.first_audio_ms = round((time.perf_counter() - speech_end) * 1000, 1)
            self.tts.say(result.answer, block=True)
            if getattr(result, "stop_reason", "") == "asked":
                follow_up = max(follow_up, ASK_FOLLOW_UP_S)  # Jarvis asked: the answer needs no wake word
            self.log(
                f"  [{timing.via}] stt {timing.stt_ms:.0f} ms, act {timing.handle_ms:.0f} ms, "
                f"reply starts {timing.first_audio_ms:.0f} ms after you stopped"
            )
        except Exception as exc:  # keep listening whatever happens in one turn
            self.log(f"  error: {type(exc).__name__}: {exc}")
            if turn == self._turn:
                self.tts.say("Sorry, something went wrong.", block=True)
        finally:
            self.timings.append(timing)
            if turn == self._turn and self.state is State.BUSY:
                if follow_up > 0:
                    self.endpointer.reset()
                    self._follow_until = time.monotonic() + follow_up
                self.set_state(State.IDLE)

    # ------------------------------------------------------- confirmations
    def listen_once(self, timeout_s: float = 7.0) -> str:
        """Called from the worker: record the next utterance and return its text ("" if none)."""
        audio = self.listen_audio_once(timeout_s)
        return self.stt.transcribe(audio) if audio is not None else ""

    def listen_audio_once(self, timeout_s: float = 10.0, no_speech_s: float | None = None):
        """Called from the worker: record the next utterance and return its audio (None if none).

        `no_speech_s` waits longer than usual for speech to begin (the admin check gives people time to answer).
        """
        self._confirm_slot.clear()
        self._confirm_ready.clear()
        cfg = self.endpointer.cfg
        usual = cfg.no_speech_timeout_s
        if no_speech_s:
            cfg.no_speech_timeout_s = no_speech_s
            timeout_s = max(timeout_s, no_speech_s + cfg.max_utterance_s)
        try:
            self.endpointer.reset()
            self.mic.clear()  # drop audio of our own question
            self.set_state(State.CONFIRMING)
            if not self._confirm_ready.wait(timeout_s):
                self.set_state(State.BUSY)
                return None
            return self._confirm_slot.get("audio")
        finally:
            cfg.no_speech_timeout_s = usual
