"""The admin gate: proves the owner is present before an admin action.

1. Jarvis shows four random digits; the owner says "Jarvis, verify me: <digits>". Fresh digits each time, so an
   old recording of the owner cannot be replayed.
2. Speech-to-text (local only: the owner's voice never leaves the laptop) must hear those digits, in order.
3. The voice must match the enrolled voiceprint.
Two failed voice tries (a cold, a noisy room) fall back to the typed admin password. See docs/adr/0015.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from jarvis.security.admin_password import AdminPassword, PasswordError

DIGIT_WORDS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]
SPOKEN = {w: str(i) for i, w in enumerate(DIGIT_WORDS)} | {"oh": "0", "o": "0", "for": "4", "to": "2", "too": "2",
                                                          "won": "1", "ate": "8", "tree": "3", "free": "3"}
VOICE_TRIES = 2
STT_PROMPT = "Jarvis, verify me: seven four two nine."


def make_challenge(length: int = 4) -> str:
    """Random digits with no digit repeated back to back (easier to say and to hear)."""
    out: list[str] = []
    while len(out) < length:
        d = str(secrets.randbelow(10))
        if not out or out[-1] != d:
            out.append(d)
    return "".join(out)


def say_digits(digits: str) -> str:
    return " ".join(DIGIT_WORDS[int(d)] for d in digits)


def heard_digits(transcript: str) -> str:
    """Every digit in a transcript, whether written as 7, seven, or Whisper's '7429' / '74-29'."""
    out = []
    for token in re.findall(r"[a-z]+|\d", transcript.lower()):
        if token.isdigit():
            out.append(token)
        elif token in SPOKEN:
            out.append(SPOKEN[token])
    return "".join(out)


def spoken_matches(transcript: str, digits: str) -> bool:
    return digits in heard_digits(transcript)


@dataclass
class GateResult:
    ok: bool
    method: str  # "voice", "password" or "none"
    detail: str
    score: float | None = None


class AdminGate:
    def __init__(self, data_dir: Path, recorder, transcriber=None, model=None, ask_password=None, out=print):
        self.data_dir = Path(data_dir)
        self.recorder = recorder  # () -> float32 mono 16 kHz audio
        self._transcriber = transcriber
        self._model = model
        self.ask_password = ask_password
        self.out = out
        self.password = AdminPassword(self.data_dir)

    @property
    def voiceprint_path(self) -> Path:
        return self.data_dir / "voice" / "voiceprint.npz"

    def transcriber(self):
        if self._transcriber is None:
            from jarvis.voice.stt import FasterWhisperSTT

            self._transcriber = FasterWhisperSTT("base", prompt=STT_PROMPT)
        return self._transcriber

    def model(self):
        if self._model is None:
            from jarvis.security.speaker import SpeakerModel

            self._model = SpeakerModel()
        return self._model

    def voice_try(self, voiceprint) -> GateResult:
        digits = make_challenge()
        self.out(f'Say: "Jarvis, verify me: {say_digits(digits)}"')
        audio = self.recorder()
        pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16)  # the transcriber takes 16-bit samples
        heard = self.transcriber().transcribe(pcm)
        if not spoken_matches(heard, digits):
            return GateResult(False, "voice", f"I heard \"{heard or '(nothing)'}\", not the digits {digits}.")
        try:
            embedding = self.model().embed(audio)
        except ValueError as exc:
            return GateResult(False, "voice", str(exc))
        ok, score = voiceprint.matches(embedding)
        detail = "Voice recognised." if ok else "The digits were right but the voice did not match well enough."
        return GateResult(ok, "voice", detail, score)

    def password_try(self) -> GateResult:
        if not self.password.is_set():
            return GateResult(False, "none", "No admin password is set (jarvis --set-password).")
        if self.ask_password is None:
            return GateResult(False, "none", "The password can only be typed at the keyboard.")
        try:
            ok = self.password.verify(self.ask_password("Admin password: "))
        except PasswordError as exc:
            return GateResult(False, "password", str(exc).capitalize() + ".")
        return GateResult(ok, "password", "Password accepted." if ok else "Wrong password.")

    def verify(self) -> GateResult:
        from jarvis.security.speaker import Voiceprint

        if self.voiceprint_path.exists():
            voiceprint = Voiceprint.load(self.voiceprint_path)
            for attempt in range(1, VOICE_TRIES + 1):
                result = self.voice_try(voiceprint)
                score = f" (match {result.score:.2f}, pass mark {voiceprint.threshold:.2f})" if result.score else ""
                self.out(result.detail + score)
                if result.ok:
                    return result
                if attempt < VOICE_TRIES:
                    self.out("Let's try once more with new digits.")
            self.out("Voice check failed; falling back to the admin password.")
        else:
            self.out("No voiceprint yet (jarvis --enroll-voice); using the admin password.")
        result = self.password_try()
        self.out(result.detail)
        return result


def verify_interactive(data_dir: Path, out=print) -> bool:
    """`jarvis --verify-me`: try the whole check at the terminal without doing any admin action."""
    import getpass

    from jarvis.voice.enroll import record_until_enter

    def recorder():
        input("  Press Enter, then say the line. ")
        return record_until_enter()

    gate = AdminGate(data_dir, recorder=recorder, ask_password=getpass.getpass, out=out)
    result = gate.verify()
    out("VERIFIED via " + result.method + "." if result.ok else "NOT verified.")
    return result.ok
