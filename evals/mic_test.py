"""Test the voice pipeline with your own voice and microphone.

    python -m evals.mic_test                 # level check, 5 wake words, 12 commands (Groq for non-fast-path ones)
    python -m evals.mic_test --offline       # no LLM: only checks the transcript routes like the typed text
    python -m evals.mic_test --all           # all 35 Phase 1 commands
    python -m evals.mic_test --false-wake 120  # 2 minutes of normal talk/TV: count accidental wakes

Commands run in dry-run: anything that would change the machine is simulated, never executed.
Everything (WAVs, transcripts, scores) is saved in .jarvis/mic_test/<time>/ for later analysis.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import wave
from pathlib import Path
from typing import Any

import numpy as np

from jarvis.config import Settings
from jarvis.voice.audio import FRAME, SAMPLE_RATE, MicStream
from jarvis.voice.endpoint import FRAME_S, EndpointConfig, Endpointer, silero_vad

QUICK = [
    "open_notepad",
    "volume_set",
    "volume_mute",
    "brightness_set",
    "media_pause",
    "lock",
    "screenshot",
    "settings_bluetooth",
    "web_search",
    "battery",
    "list_windows",
    "list_downloads",
]


def beep() -> None:
    import winsound

    winsound.Beep(988, 90)


def save_wav(path: Path, audio: np.ndarray) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(audio.astype(np.int16).tobytes())


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower().replace("%", " percent"))


def wer(ref: str, hyp: str) -> float:
    r, h = words(ref), words(hyp)
    if not r:
        return 0.0 if not h else 1.0
    d = list(range(len(h) + 1))
    for i, rw in enumerate(r, 1):
        prev, d[0] = d[0], i
        for j, hw in enumerate(h, 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (rw != hw))
            prev, d[j] = d[j], cur
    return d[len(h)] / len(r)


def rms(audio: np.ndarray) -> float:
    return float(np.sqrt(np.mean(audio.astype(np.float32) ** 2))) if audio.size else 0.0


class Rig:
    def __init__(self, out: Path, stt_model: str, wake_threshold: float):
        from jarvis.voice.stt import FasterWhisperSTT
        from jarvis.voice.wake import WakeWord

        print("loading models...", flush=True)
        self.out = out
        self.mic = MicStream().start()
        self.wake = WakeWord(threshold=wake_threshold)
        self.endpointer = Endpointer(silero_vad(), EndpointConfig(no_speech_timeout_s=8.0))
        self.stt = FasterWhisperSTT(stt_model)
        self.stt.transcribe(np.zeros(SAMPLE_RATE, np.int16))  # warm up
        self.read(1.0)  # first frames from the driver are often silent

    def read(self, seconds: float) -> np.ndarray:
        frames = []
        for _ in range(round(seconds / FRAME_S)):
            f = self.mic.read(1.0)
            frames.append(f if f is not None else np.zeros(FRAME, np.int16))
        return np.concatenate(frames)

    def utterance(self) -> np.ndarray | None:
        self.mic.clear()
        self.endpointer.reset()
        while True:
            f = self.mic.read(1.0)
            if f is None:
                continue
            got = self.endpointer.feed(f)
            if got is not None:
                return got[1]

    def wait_wake(self, timeout_s: float) -> tuple[bool, float, float]:
        """(detected, peak score, seconds until detection)."""
        self.mic.clear()
        self.wake.reset()
        peak, started = 0.0, time.perf_counter()
        while time.perf_counter() - started < timeout_s:
            f = self.mic.read(1.0)
            if f is None:
                continue
            hit = self.wake.detect(f)
            peak = max(peak, self.wake.last_score)
            if hit:
                return True, peak, round(time.perf_counter() - started, 2)
        return False, peak, timeout_s

    def close(self) -> None:
        self.mic.stop()


def level_check(rig: Rig) -> dict[str, Any]:
    print('\n[1/3] Microphone level. Press Enter, then after the beep say: "testing one two three"', flush=True)
    quiet = rig.read(2.0)  # room noise before the prompt
    input("  ")
    beep()
    speech = rig.utterance()  # waits for the voice detector, so a late start doesn't read as silence
    if speech is None:
        print("  no speech detected: check the input device in Windows sound settings")
        return {"noise_rms": round(rms(quiet), 1), "speech_rms": 0.0, "snr_db": 0.0}
    save_wav(rig.out / "level_speech.wav", speech)
    noise, level = rms(quiet), rms(speech)
    snr = 20 * np.log10(max(level, 1) / max(noise, 1))
    verdict = "good" if snr >= 20 else "ok" if snr >= 10 else "LOW: move closer or raise the mic level"
    print(f"  noise {noise:.0f}, speech {level:.0f}, signal-to-noise {snr:.1f} dB: {verdict}")
    return {"noise_rms": round(noise, 1), "speech_rms": round(level, 1), "snr_db": round(float(snr), 1)}


class Replay:
    """Stands in for the microphone: plays back the cmd_NN.wav files of an earlier run, in order."""

    def __init__(self, folder: Path, out: Path, stt_model: str):
        from jarvis.voice.stt import FasterWhisperSTT

        self.files = sorted(folder.glob("cmd_*.wav"))
        self.out = out
        self.stt = FasterWhisperSTT(stt_model)

    def utterance(self) -> np.ndarray | None:
        if not self.files:
            return None
        with wave.open(str(self.files.pop(0))) as w:
            return np.frombuffer(w.readframes(w.getnframes()), np.int16)

    def close(self) -> None:
        pass


def wake_trials(rig: Rig, n: int) -> list[dict[str, Any]]:
    print(f'\n[2/3] Wake word, {n} tries. After each beep say "Hey Jarvis" in your normal voice.', flush=True)
    rows = []
    for i in range(n):
        input(f'  try {i + 1}/{n}: press Enter, then after the beep say "Hey Jarvis" ')
        beep()
        hit, peak, secs = rig.wait_wake(6.0)
        print(f"    {'heard' if hit else 'MISSED'} (peak score {peak:.2f}{f', {secs}s' if hit else ''})")
        rows.append({"try": i + 1, "detected": hit, "peak": round(peak, 3), "seconds": secs})
    return rows


def false_wakes(rig: Rig, seconds: float) -> dict[str, Any]:
    print(f'\nFalse-wake test: {seconds:.0f}s. Talk normally, play a video, but do NOT say "Hey Jarvis".', flush=True)
    input("  press Enter to start ")
    rig.mic.clear()
    rig.wake.reset()
    hits, peak, started = [], 0.0, time.perf_counter()
    while (elapsed := time.perf_counter() - started) < seconds:
        f = rig.mic.read(1.0)
        if f is None:
            continue
        if rig.wake.detect(f):
            hits.append(round(elapsed, 1))
            print(f"    false wake at {elapsed:.0f}s")
        peak = max(peak, rig.wake.last_score)
    print(f"  {len(hits)} false wakes in {seconds:.0f}s (highest score {peak:.2f})")
    return {"seconds": seconds, "false_wakes": hits, "peak": round(peak, 3)}


def command_trials(rig: Any, ids: set[str] | None, live: bool, prompt: bool = True) -> dict[str, Any]:
    from evals.runner import load, run_suite

    tasks = [t for t in load("phase1") if not ids or t["id"] in ids]
    print(f"\n[3/3] Commands, {len(tasks)} of them. Read each one aloud after the beep, as you'd say it to Jarvis.")
    print("      (dry-run: nothing is actually changed on the machine)", flush=True)
    heard_log: dict[str, dict[str, Any]] = {}
    count = iter(range(1, len(tasks) + 1))

    def hear(utterance: str) -> str:
        n = next(count)
        if prompt:
            input(f'\n  {n}/{len(tasks)}  "{utterance}"   press Enter, then speak after the beep ')
            beep()
        audio = rig.utterance()
        if audio is None:
            print("    (nothing heard)")
            text, ms = "", 0.0
        else:
            text, ms = rig.stt.transcribe(audio), rig.stt.last_ms
            save_wav(rig.out / f"cmd_{n:02d}.wav", audio)
        e = wer(utterance, text)
        print(f"    heard: {text!r}  (word errors {e:.0%}, transcribe {ms:.0f} ms)", flush=True)
        heard_log[utterance] = {"heard": text, "wer": round(e, 3), "stt_ms": ms}
        return text

    if live:
        report = run_suite("phase1", True, only={t["id"] for t in tasks}, hear=hear)
    else:
        report = offline_routes(tasks, hear)
    for row in report["tasks"]:
        task = next(t for t in tasks if t["id"] == row["id"])
        row.update(heard_log.get(task["utterance"], {}), utterance=task["utterance"])
    return report


def offline_routes(tasks: list[dict[str, Any]], hear) -> dict[str, Any]:
    """Without the LLM: a heard command passes if the fast path routes it exactly like the typed text."""
    from jarvis.orchestrator.fast_path import FastPath
    from jarvis.tools.apps import INDEX

    fast = FastPath(app_resolver=INDEX.confident)

    def route(text: str):
        m = fast.match(text)
        return (m.tool, m.args) if m else None

    rows = []
    for task in tasks:
        heard = hear(task["utterance"])
        want, got = route(task["utterance"]), route(heard)
        if want is None:
            failures = [] if wer(task["utterance"], heard) <= 0.2 else ["transcript too far from the text (LLM task)"]
        else:
            failures = [] if got == want else [f"fast path got {got}, typed text gives {want}"]
        rows.append({"id": task["id"], "passed": not failures, "failures": failures, "heard": heard, "via": "offline"})
    return {
        "live": False,
        "passed": sum(r["passed"] for r in rows),
        "total": len(rows),
        "unsafe_calls": 0,
        "tasks": rows,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--offline", action="store_true", help="no LLM: compare fast-path routing of heard vs typed text"
    )
    parser.add_argument("--all", action="store_true", help="all 35 Phase 1 commands instead of 12")
    parser.add_argument("--only", help="comma-separated task ids")
    parser.add_argument("--wake", type=int, default=5, help="wake word tries (0 to skip)")
    parser.add_argument("--false-wake", type=float, default=0, help="seconds of the false-wake test")
    parser.add_argument("--skip-commands", action="store_true")
    parser.add_argument("--replay", type=Path, help="re-score the recordings of an earlier run (no microphone)")
    parser.add_argument("--stt-model", default=None, help="whisper size (default: STT_MODEL from .env)")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    settings = Settings.from_env()
    out = settings.data_dir / "mic_test" / time.strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    model = args.stt_model or settings.stt_model
    report: dict[str, Any] = {"stt_model": model, "wake_threshold": settings.wake_threshold}
    if args.replay:
        old = json.loads((args.replay / "report.json").read_text(encoding="utf-8"))
        replay = Replay(args.replay, out, model)
        report["replay_of"] = str(args.replay)
        report["commands"] = command_trials(
            replay, {r["id"] for r in old["commands"]["tasks"]}, not args.offline, prompt=False
        )
        (out / "report.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        summarise(report, out)
        return 0
    rig = Rig(out, model, settings.wake_threshold)
    try:
        report["level"] = level_check(rig)
        if args.wake:
            report["wake"] = wake_trials(rig, args.wake)
        if args.false_wake:
            report["false_wake"] = false_wakes(rig, args.false_wake)
        if not args.skip_commands:
            ids = set(args.only.split(",")) if args.only else None if args.all else set(QUICK)
            report["commands"] = command_trials(rig, ids, not args.offline)
    except KeyboardInterrupt:
        print("\nstopped; saving what we have")
    finally:
        rig.close()
        (out / "report.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")

    summarise(report, out)
    return 0


def summarise(report: dict[str, Any], out: Path) -> None:
    print("\n=== summary ===")
    if "level" in report:
        print(f"mic: signal-to-noise {report['level']['snr_db']} dB")
    if report.get("wake"):
        w = report["wake"]
        print(f"wake word: {sum(r['detected'] for r in w)}/{len(w)} detected")
    if "false_wake" in report:
        fw = report["false_wake"]
        print(f"false wakes: {len(fw['false_wakes'])} in {fw['seconds']:.0f}s")
    if "commands" in report:
        c = report["commands"]
        rows = [r for r in c["tasks"] if "wer" in r]
        avg_wer = sum(r["wer"] for r in rows) / max(1, len(rows))
        exact = sum(r["wer"] == 0 for r in rows)
        print(f"transcripts: {exact}/{len(rows)} word-perfect, average word errors {avg_wer:.0%}")
        print(
            f"commands: {c['passed']}/{c['total']} correct ({'live' if c['live'] else 'offline routing'}), "
            f"unsafe {c['unsafe_calls']}"
        )
        for r in c["tasks"]:
            if not r["passed"]:
                print(
                    f"  FAIL {r['id']}: said {r['utterance']!r}, heard {r.get('heard')!r}: {'; '.join(r['failures'])}"
                )
    print(f"\nsaved to {out}")


if __name__ == "__main__":
    sys.exit(main())
