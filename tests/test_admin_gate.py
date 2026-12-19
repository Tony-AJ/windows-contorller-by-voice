"""Admin gate: random digit challenge, voice match, password fallback. No microphone or models needed."""

import numpy as np
import pytest

from jarvis.security import admin_gate as g
from jarvis.security import admin_password as ap
from jarvis.security.admin_password import AdminPassword
from jarvis.security.speaker import Voiceprint

PASSWORD = "blue-Kettle-42"


@pytest.fixture(autouse=True)
def fast_scrypt(monkeypatch):
    monkeypatch.setattr(ap, "SCRYPT", {"n": 2**10, "r": 8, "p": 1})


def unit(v):
    return np.asarray(v, np.float32) / np.linalg.norm(v)


OWNER = unit(np.random.default_rng(0).normal(size=256))
STRANGER = unit(np.random.default_rng(1).normal(size=256))


class FakeModel:
    def __init__(self, vector):
        self.vector = vector

    def embed(self, audio):
        return self.vector


class SaysChallenge:
    """A transcriber that hears whatever digits the gate just asked for (or a fixed wrong text)."""

    def __init__(self, gate_lines, wrong=None):
        self.lines, self.wrong = gate_lines, wrong

    def transcribe(self, pcm):
        assert pcm.dtype == np.int16
        return self.wrong or self.lines[-1].replace("Say: ", "").strip('"')


def make_gate(tmp_path, voice=OWNER, wrong=None, password=None, enrolled=True, with_password=True):
    if enrolled:
        Voiceprint.from_embeddings([OWNER] * 5, threshold=0.6).save(tmp_path / "voice" / "voiceprint.npz")
    if with_password:
        AdminPassword(tmp_path).set(PASSWORD)
    lines = []
    gate = g.AdminGate(tmp_path, recorder=lambda: np.zeros(16000, np.float32), transcriber=SaysChallenge(lines, wrong),
                       model=FakeModel(voice), ask_password=(lambda _: password) if password else None,
                       out=lines.append)
    return gate, lines


def test_challenge_is_random_and_readable():
    seen = {g.make_challenge() for _ in range(50)}
    assert len(seen) > 40
    assert all(len(c) == 4 and all(a != b for a, b in zip(c, c[1:], strict=False)) for c in seen)
    assert g.say_digits("7429") == "seven four two nine"


@pytest.mark.parametrize("heard", ["Jarvis, verify me: seven four two nine.", "Verify me 7429", "verify me, 74-29",
                                   "seven for two nine"])
def test_digits_heard_in_many_spellings(heard):
    assert g.spoken_matches(heard, "7429")


def test_wrong_or_reordered_digits_rejected():
    assert not g.spoken_matches("verify me four seven two nine", "7429")
    assert not g.spoken_matches("verify me", "7429")


def test_owner_voice_passes(tmp_path):
    gate, _ = make_gate(tmp_path)
    result = gate.verify()
    assert result.ok and result.method == "voice" and result.score > 0.9


def test_stranger_falls_back_to_password(tmp_path):
    gate, lines = make_gate(tmp_path, voice=STRANGER, password=PASSWORD)
    result = gate.verify()
    assert result.ok and result.method == "password"
    assert sum("Say:" in line for line in lines) == g.VOICE_TRIES


def test_replayed_recording_with_old_digits_fails(tmp_path):
    gate, _ = make_gate(tmp_path, wrong="Jarvis, verify me: one two three four five.", password="wrong-guess-1")
    assert not gate.verify().ok


def test_stranger_without_password_entry_is_refused(tmp_path):
    gate, _ = make_gate(tmp_path, voice=STRANGER)
    result = gate.verify()
    assert not result.ok and "typed" in result.detail


def test_no_voiceprint_uses_password(tmp_path):
    gate, _ = make_gate(tmp_path, enrolled=False, password=PASSWORD)
    assert gate.verify().method == "password"


def test_nothing_set_up_is_refused(tmp_path):
    gate, _ = make_gate(tmp_path, enrolled=False, with_password=False, password=PASSWORD)
    result = gate.verify()
    assert not result.ok and "--set-password" in result.detail


def test_lockout_reported(tmp_path):
    gate, _ = make_gate(tmp_path, voice=STRANGER, password="wrong-guess-1")
    for _ in range(ap.MAX_FAILURES):
        gate.password_try()
    gate.ask_password = lambda _: PASSWORD
    result = gate.password_try()
    assert not result.ok and "locked" in result.detail
