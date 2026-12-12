"""Speech to text. Local faster-whisper on CPU (default) or Groq's hosted Whisper.

Audio arrives as int16 numpy arrays and is passed to faster-whisper directly, so no
audio file decoding (PyAV) is involved.
"""

from __future__ import annotations

import io
import os
import time
import wave
from typing import Protocol

import numpy as np

from jarvis.voice.audio import SAMPLE_RATE, to_float

# Whisper sometimes "hears" these in silence or noise
HALLUCINATIONS = {"", "you", "thank you", "thanks for watching", "thank you for watching", "bye", "."}


class Transcriber(Protocol):
    name: str

    def transcribe(self, audio: np.ndarray) -> str: ...


def clean(text: str) -> str:
    text = " ".join(text.split())
    return "" if text.lower().strip(" .!?") in HALLUCINATIONS else text


class FasterWhisperSTT:
    def __init__(self, model: str = "base", threads: int | None = None, language: str = "en"):
        from faster_whisper import WhisperModel

        self.name = f"faster-whisper/{model}"
        self.language = language
        self.model = WhisperModel(
            model, device="cpu", compute_type="int8", cpu_threads=threads or min(8, os.cpu_count() or 4)
        )
        self.last_ms = 0.0

    def transcribe(self, audio: np.ndarray) -> str:
        started = time.perf_counter()
        segments, _ = self.model.transcribe(
            to_float(audio),
            language=self.language,
            beam_size=1,
            without_timestamps=True,
            condition_on_previous_text=False,
            vad_filter=False,
        )
        text = clean(" ".join(s.text.strip() for s in segments))
        self.last_ms = round((time.perf_counter() - started) * 1000, 1)
        return text


def wav_bytes(audio: np.ndarray) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(audio.astype(np.int16).tobytes())
    return buf.getvalue()


class GroqSTT:
    """Hosted Whisper. Faster on long speech, but audio leaves the machine and counts against Groq limits."""

    def __init__(self, api_key: str, model: str = "whisper-large-v3-turbo", language: str = "en"):
        import httpx

        self.name = f"groq/{model}"
        self.model = model
        self.language = language
        self.client = httpx.Client(
            base_url="https://api.groq.com/openai/v1", headers={"Authorization": f"Bearer {api_key}"}, timeout=30
        )
        self.last_ms = 0.0

    def transcribe(self, audio: np.ndarray) -> str:
        started = time.perf_counter()
        response = self.client.post(
            "/audio/transcriptions",
            files={"file": ("speech.wav", wav_bytes(audio), "audio/wav")},
            data={"model": self.model, "language": self.language, "response_format": "json", "temperature": "0"},
        )
        response.raise_for_status()
        self.last_ms = round((time.perf_counter() - started) * 1000, 1)
        return clean(response.json().get("text", ""))


def build(engine: str, model: str = "base", groq_key: str = "") -> Transcriber:
    if engine == "groq":
        if not groq_key:
            raise ValueError("STT_ENGINE=groq needs GROQ_API_KEY")
        return GroqSTT(groq_key)
    return FasterWhisperSTT(model)
