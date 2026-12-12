"""Microphone capture: 16 kHz mono int16 in 80 ms frames (what openWakeWord and Silero expect)."""

from __future__ import annotations

import queue

import numpy as np

SAMPLE_RATE = 16000
FRAME = 1280  # 80 ms


class MicStream:
    def __init__(self, device: int | str | None = None, max_queued: int = 200):
        self.device = device
        self.frames: queue.Queue[np.ndarray] = queue.Queue(maxsize=max_queued)
        self.dropped = 0
        self._stream = None

    def _callback(self, indata, frames, time_info, status) -> None:
        try:
            self.frames.put_nowait(indata[:, 0].copy())
        except queue.Full:
            self.dropped += 1  # consumer stalled; dropping old audio is better than blocking the driver

    def start(self) -> MicStream:
        import sounddevice as sd

        self._stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="int16",
            blocksize=FRAME,
            device=self.device,
            callback=self._callback,
        )
        self._stream.start()
        return self

    def read(self, timeout: float = 0.5) -> np.ndarray | None:
        try:
            return self.frames.get(timeout=timeout)
        except queue.Empty:
            return None

    def clear(self) -> None:
        while not self.frames.empty():
            try:
                self.frames.get_nowait()
            except queue.Empty:
                break

    def stop(self) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None


def to_float(audio: np.ndarray) -> np.ndarray:
    return audio.astype(np.float32) / 32768.0
