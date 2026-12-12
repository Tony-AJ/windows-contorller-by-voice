"""Render text to 16 kHz int16 audio with a Windows voice, in memory. For tests and the voice eval."""

from __future__ import annotations

import numpy as np

SAPI_16K_16BIT_MONO = 18


def synthesize(text: str, voice_hint: str = "", rate: int = 0) -> np.ndarray:
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    voice = win32com.client.Dispatch("SAPI.SpVoice")
    if voice_hint:
        voices = voice.GetVoices()
        for i in range(voices.Count):
            if voice_hint.lower() in voices.Item(i).GetDescription().lower():
                voice.Voice = voices.Item(i)
                break
    voice.Rate = rate
    stream = win32com.client.Dispatch("SAPI.SpMemoryStream")
    fmt = win32com.client.Dispatch("SAPI.SpAudioFormat")
    fmt.Type = SAPI_16K_16BIT_MONO
    stream.Format = fmt
    voice.AudioOutputStream = stream
    voice.Speak(text)
    data = bytes(stream.GetData())
    return np.frombuffer(data, dtype=np.int16).copy()
