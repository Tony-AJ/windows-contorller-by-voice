"""Voice enrollment for admin actions: record the owner's voice, phrase by phrase, through Jarvis's own microphone.

    jarvis --enroll-voice            # shows each phrase; Enter to start, Enter to stop
    jarvis --enroll-voice DIR        # use WAV/MP3/M4A files recorded elsewhere instead

Recordings stay in .jarvis/voice/ (never committed, never uploaded). See docs/adr/0015.
"""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

SAMPLE_RATE = 16000
PHRASES = [
    "Hey Jarvis, this is my voice.",
    "The quick brown fox jumps over the lazy dog.",
    "Open the settings and check for updates.",
    "My favourite colour is blue and I like music.",
    "Today is a good day to finish the project.",
    "Please restart the computer after saving everything.",
    "Jarvis, verify me: one two three four five.",
    "Jarvis, verify me: six seven eight nine zero.",
    "Remind me tomorrow morning at nine o'clock.",
    "Turn the volume down and play the next song.",
    "Hey Jarvis, this is my voice.",
    "Jarvis, verify me: one two three four five.",
    "Jarvis, verify me: six seven eight nine zero.",
]
MIN_SECONDS = 1.5
MAX_SECONDS = 12.0
QUIET_RMS = 0.01  # below this the microphone barely heard anything
CLIP_LEVEL = 0.99


def voice_dir(data_dir: Path) -> Path:
    return data_dir / "voice"


def check(audio: np.ndarray) -> str | None:
    """What is wrong with a recording (float32 mono, 16 kHz), or None if it is usable."""
    seconds = len(audio) / SAMPLE_RATE
    if seconds < MIN_SECONDS:
        return f"too short ({seconds:.1f} s); read the whole line"
    if seconds > MAX_SECONDS:
        return f"too long ({seconds:.0f} s); press Enter right after the line"
    level = float(np.sqrt(np.mean(audio**2))) if len(audio) else 0.0
    if level < QUIET_RMS:
        return "too quiet; speak a little louder or move closer to the laptop"
    if float(np.mean(np.abs(audio) >= CLIP_LEVEL)) > 0.001:
        return "too loud (the sound clipped); speak a little softer"
    return None


def save_wav(path: Path, audio: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.tobytes())


def load_audio(path: Path) -> np.ndarray:
    """Any audio file (wav, mp3, m4a, ...) as float32 mono 16 kHz, decoded with PyAV."""
    import av

    parts = []
    with av.open(str(path)) as container:
        resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
        for frame in container.decode(audio=0):
            for out in resampler.resample(frame):
                parts.append(out.to_ndarray().reshape(-1))
        for out in resampler.resample(None):
            parts.append(out.to_ndarray().reshape(-1))
    if not parts:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(parts).astype(np.float32) / 32768.0


def record_until_enter(input_fn=input) -> np.ndarray:
    import queue

    import sounddevice as sd

    chunks: queue.Queue = queue.Queue()

    def callback(indata, frames, time_info, status):  # noqa: ARG001
        chunks.put(indata[:, 0].copy())

    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", callback=callback):
        input_fn("  ...recording. Press Enter when you have finished the line. ")
    parts = []
    while not chunks.empty():
        parts.append(chunks.get())
    return np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)


def enroll_from_mic(data_dir: Path, input_fn=input, out=print, recorder=None) -> list[Path]:
    recorder = recorder or (lambda: record_until_enter(input_fn))
    folder = voice_dir(data_dir)
    out("Voice enrollment for admin actions. Use a quiet room and the laptop's microphone.")
    out(f"{len(PHRASES)} short lines. For each: press Enter, read the line naturally, press Enter.\n")
    saved = []
    for i, phrase in enumerate(PHRASES, 1):
        while True:
            input_fn(f'[{i}/{len(PHRASES)}] Say: "{phrase}"  -- press Enter to start ')
            audio = recorder()
            problem = check(audio)
            if problem is None:
                path = folder / f"voice{i:02d}.wav"
                save_wav(path, audio)
                saved.append(path)
                out(f"  saved ({len(audio) / SAMPLE_RATE:.1f} s)\n")
                break
            out(f"  {problem}. Let's do that line again.\n")
    return saved


def enroll_from_files(source: Path, data_dir: Path, out=print) -> list[Path]:
    files = sorted(p for p in source.iterdir() if p.suffix.lower() in (".wav", ".mp3", ".m4a", ".ogg", ".flac"))
    if not files:
        raise ValueError(f"no audio files in {source}")
    saved = []
    for i, src in enumerate(files, 1):
        audio = load_audio(src)
        problem = check(audio) if len(audio) / SAMPLE_RATE <= MAX_SECONDS else None  # long files are fine here
        if problem and "too long" not in problem:
            out(f"  skipped {src.name}: {problem}")
            continue
        path = voice_dir(data_dir) / f"voice{i:02d}.wav"
        save_wav(path, audio)
        saved.append(path)
        out(f"  {src.name}: {len(audio) / SAMPLE_RATE:.1f} s")
    return saved


def calibrated_threshold(self_scores: list[float], low: float = 0.55, high: float = 0.70) -> float:
    """Per owner: a little under their own typical match, never below `low` (a different voice reached ~0.48 in
    testing) nor above `high` (a hoarse day must still pass with a good recording)."""
    scores = np.asarray(self_scores)
    return float(np.clip(scores.mean() - 2.5 * scores.std(), low, high))


def build_voiceprint(data_dir: Path, files: list[Path] | None = None, model=None, out=print):
    from jarvis.security.speaker import SpeakerModel, Voiceprint

    files = files or sorted(voice_dir(data_dir).glob("voice*.wav"))
    model = model or SpeakerModel()
    embeddings = []
    for f in files:
        try:
            embeddings.append(model.embed(load_audio(f)))
        except ValueError as exc:
            out(f"  skipped {f.name}: {exc}")
    print_ = Voiceprint.from_embeddings(embeddings)
    scores = print_.self_scores()
    print_.threshold = calibrated_threshold(scores)
    print_.save(voice_dir(data_dir) / "voiceprint.npz")
    out(f"Voiceprint saved from {len(embeddings)} recordings. Your recordings match each other at "
        f"{min(scores):.2f}-{max(scores):.2f}; the pass mark is {print_.threshold:.2f}.")  # fmt: skip
    weak = [f.name for f, s in zip(files, scores, strict=False) if s < print_.threshold]
    if weak:
        out(f"These recordings match less well (noise? different distance?): {', '.join(weak)}. "
            "You can record again any time with jarvis --enroll-voice.")
    return print_
