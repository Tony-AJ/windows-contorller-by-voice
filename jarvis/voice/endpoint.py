"""End-of-speech detection with Silero VAD: collect one utterance after the wake word."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from jarvis.voice.audio import FRAME, SAMPLE_RATE

FRAME_S = FRAME / SAMPLE_RATE  # 0.08


@dataclass
class EndpointConfig:
    start_threshold: float = 0.5  # speech probability that counts as speech
    end_threshold: float = 0.35  # below this counts as silence (hysteresis)
    start_frames: int = 2  # consecutive speech frames to start (160 ms)
    end_silence_s: float = 0.8  # silence after speech that ends the utterance
    no_speech_timeout_s: float = 6.0  # nothing said after the wake word
    max_utterance_s: float = 15.0
    preroll_s: float = 0.4  # audio kept from just before speech started


def silero_vad() -> Callable[[np.ndarray], float]:
    from openwakeword.vad import VAD

    vad = VAD()

    def predict(frame: np.ndarray) -> float:
        return float(vad.predict(frame, frame_size=FRAME // 2))

    predict.reset = vad.reset_states  # type: ignore[attr-defined]
    return predict


class Endpointer:
    """Feed 80 ms frames; `feed` returns None while listening, else ("speech", audio) or ("timeout", None)."""

    def __init__(self, vad: Callable[[np.ndarray], float], config: EndpointConfig | None = None):
        self.vad = vad
        self.cfg = config or EndpointConfig()
        self.reset()

    def reset(self) -> None:
        if hasattr(self.vad, "reset"):
            self.vad.reset()
        self.preroll: deque[np.ndarray] = deque(maxlen=max(1, round(self.cfg.preroll_s / FRAME_S)))
        self.frames: list[np.ndarray] = []
        self.started = False
        self.run = 0
        self.silence = 0
        self.elapsed = 0

    def feed(self, frame: np.ndarray):
        self.elapsed += 1
        p = self.vad(frame)
        if not self.started:
            self.preroll.append(frame)
            self.run = self.run + 1 if p >= self.cfg.start_threshold else 0
            if self.run >= self.cfg.start_frames:
                self.started = True
                self.frames = list(self.preroll)
            elif self.elapsed * FRAME_S >= self.cfg.no_speech_timeout_s:
                return ("timeout", None)
            return None
        self.frames.append(frame)
        self.silence = self.silence + 1 if p < self.cfg.end_threshold else 0
        if self.silence * FRAME_S >= self.cfg.end_silence_s or len(self.frames) * FRAME_S >= self.cfg.max_utterance_s:
            return ("speech", np.concatenate(self.frames))
        return None
