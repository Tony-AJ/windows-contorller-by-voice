import sys
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from jarvis.tools.base import RiskTier
from jarvis.voice.assistant import State, VoiceAssistant
from jarvis.voice.audio import FRAME
from jarvis.voice.confirm import VoiceConfirmer, is_yes
from jarvis.voice.endpoint import EndpointConfig, Endpointer
from jarvis.voice.hotkey import parse as parse_hotkey
from jarvis.voice.stt import clean, confident, strip_wake
from jarvis.voice.tts import NullTTS, speakable

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")

SPEECH = np.full(FRAME, 1000, dtype=np.int16)
SILENCE = np.zeros(FRAME, dtype=np.int16)


def fake_vad(frame):  # "speech" when the frame is loud
    return 0.9 if np.abs(frame).mean() > 100 else 0.05


# ---------------------------------------------------------------- yes / no


@pytest.mark.parametrize("text", ["Yes.", "yeah", "Yes, do it", "sure", "go ahead", "okay", "Jarvis yes"])
def test_yes(text):
    assert is_yes(text)


@pytest.mark.parametrize("text", ["no", "No, don't.", "", "yes no", "yes, wait", "maybe", "what?", "I'm not sure"])
def test_not_yes(text):
    assert not is_yes(text)


def test_voice_confirmer_asks_and_listens():
    said = []
    c = VoiceConfirmer(speak=said.append, listen=lambda: "yes please", log=lambda s: None)
    assert c("delete old.txt", RiskTier.DESTRUCTIVE) is True
    assert "delete old.txt" in said[0]
    c2 = VoiceConfirmer(speak=said.append, listen=lambda: "", log=lambda s: None)
    assert c2("delete old.txt", RiskTier.DESTRUCTIVE) is False  # silence is no


# --------------------------------------------------------------- endpointer


def test_endpointer_collects_one_utterance_with_preroll():
    ep = Endpointer(fake_vad, EndpointConfig(end_silence_s=0.4, preroll_s=0.16))
    out = None
    for f in [SILENCE] * 3 + [SPEECH] * 10 + [SILENCE] * 10:
        out = ep.feed(f) or out
        if out:
            break
    assert out[0] == "speech"
    n_frames = len(out[1]) // FRAME
    assert 10 <= n_frames <= 10 + 2 + 5  # speech + preroll + trailing silence


def test_endpointer_times_out_without_speech():
    ep = Endpointer(fake_vad, EndpointConfig(no_speech_timeout_s=0.4))
    results = [ep.feed(SILENCE) for _ in range(10)]
    assert ("timeout", None) in results


def test_endpointer_caps_length():
    ep = Endpointer(fake_vad, EndpointConfig(max_utterance_s=0.8))
    out = None
    for _ in range(50):
        out = ep.feed(SPEECH)
        if out:
            break
    assert out[0] == "speech"


# -------------------------------------------------------------- text helpers


def test_speakable():
    assert speakable("**Done**, see `C:\\Users\\me\\Desktop\\notes.txt`") == "Done, see notes.txt"
    assert "a link" in speakable("Opened https://example.com/x")
    assert len(speakable("word " * 300)) <= 404


def test_stt_clean_drops_hallucinations():
    assert clean(" Thank you. ") == ""
    assert clean("open   notepad") == "open notepad"


# ------------------------------------------------------- assistant state machine


class FakeMic:
    def __init__(self):
        self.cleared = 0

    def read(self, timeout=0.3):
        return None

    def clear(self):
        self.cleared += 1


class FakeWake:
    def __init__(self):
        self.fire = False

    def detect(self, frame):
        fired, self.fire = self.fire, False
        return fired


class FakeSTT:
    name = "fake"

    def __init__(self, texts):
        self.texts = list(texts)

    def transcribe(self, audio):
        return self.texts.pop(0) if self.texts else ""


def make(texts, handle):
    wake = FakeWake()
    tts = NullTTS(sink=lambda s: None)
    a = VoiceAssistant(
        FakeMic(), wake, Endpointer(fake_vad, EndpointConfig(end_silence_s=0.16)), FakeSTT(texts), tts, handle,
        log=lambda s: None,
    )  # fmt: skip
    return a, wake, tts


def speak_utterance(a):
    for f in [SPEECH] * 4 + [SILENCE] * 4:
        a.step(f)


def wait_idle(a, timeout=3.0):
    end = time.time() + timeout
    while a.state is not State.IDLE and time.time() < end:
        time.sleep(0.01)


def test_wake_listen_handle_speak():
    handled = []
    a, wake, tts = make(["mute"], lambda t: handled.append(t) or SimpleNamespace(answer="Muted.", via="fast"))
    a.step(SILENCE)
    assert a.state is State.IDLE  # no wake word, nothing happens
    wake.fire = True
    a.step(SILENCE)
    assert a.state is State.LISTENING
    speak_utterance(a)
    wait_idle(a)
    assert handled == ["mute"] and tts.said == ["Muted."]
    assert a.timings[-1].via == "fast"


def test_stop_word_does_not_reach_session():
    handled = []
    a, wake, tts = make(["stop"], lambda t: handled.append(t))
    wake.fire = True
    a.step(SILENCE)
    speak_utterance(a)
    wait_idle(a)
    assert handled == [] and tts.said == []


def test_barge_in_silences_stale_answer():
    gate = threading.Event()

    def slow(text):
        gate.wait(2)
        return SimpleNamespace(answer="old answer", via="agent")

    a, wake, tts = make(["first question"], slow)
    wake.fire = True
    a.step(SILENCE)
    speak_utterance(a)
    assert a.state is State.BUSY
    wake.fire = True  # user says "Hey Jarvis" again while it is thinking
    a.step(SILENCE)
    assert a.state is State.LISTENING
    gate.set()
    time.sleep(0.2)
    assert "old answer" not in tts.said


def test_listen_once_for_confirmation():
    a, wake, tts = make(["yes"], lambda t: None)
    a.set_state(State.BUSY)
    answer = {}
    t = threading.Thread(target=lambda: answer.setdefault("text", a.listen_once(timeout_s=2)))
    t.start()
    end = time.time() + 2
    while a.state is not State.CONFIRMING and time.time() < end:
        time.sleep(0.01)
    speak_utterance(a)
    t.join(3)
    assert answer["text"] == "yes" and a.mic.cleared == 1


def test_listen_once_times_out_to_empty():
    a, wake, tts = make([], lambda t: None)
    a.set_state(State.BUSY)
    assert a.listen_once(timeout_s=0.1) == ""


# ------------------------------------------------------------ real models


@windows_only
def test_sapi_to_whisper_round_trip():
    pytest.importorskip("faster_whisper")
    from jarvis.voice.stt import FasterWhisperSTT
    from jarvis.voice.synth import synthesize

    audio = synthesize("Set the volume to thirty percent.", "zira")
    assert audio.dtype == np.int16 and len(audio) > 16000
    text = FasterWhisperSTT("base").transcribe(audio).lower()
    assert "volume" in text and ("30" in text or "thirty" in text)


@windows_only
def test_wake_word_does_not_fire_on_silence_or_other_speech():
    pytest.importorskip("openwakeword")
    from jarvis.voice.synth import synthesize
    from jarvis.voice.wake import WakeWord

    wake = WakeWord()
    audio = np.concatenate([np.zeros(16000, np.int16), synthesize("Open notepad and set the volume.", "zira")])
    fired = any(wake.detect(audio[i : i + FRAME]) for i in range(0, len(audio) - FRAME, FRAME))
    assert not fired


@windows_only
def test_wake_word_fires_on_hey_jarvis():
    pytest.importorskip("openwakeword")
    from jarvis.voice.synth import synthesize
    from jarvis.voice.wake import WakeWord

    wake = WakeWord(threshold=0.3)
    hits = 0
    for voice in ("zira", "hazel"):
        audio = np.concatenate([np.zeros(8000, np.int16), synthesize("Hey Jarvis", voice), np.zeros(16000, np.int16)])
        hits += any(wake.detect(audio[i : i + FRAME]) for i in range(0, len(audio) - FRAME, FRAME))
        wake.reset()
    assert hits >= 1, "synthetic 'Hey Jarvis' never woke the model"


@pytest.mark.parametrize(
    "heard, command",
    [
        ("Hey Jarvis, lock my computer.", "Lock my computer."),
        ("hey jarvis set the volume to 30", "Set the volume to 30"),
        ("Jarvis: take a screenshot", "Take a screenshot"),
        ("OK Jarvis, mute.", "Mute."),
        ("Open Notepad.", "Open Notepad."),
        ("thanks Jarvis, that's all", "thanks Jarvis, that's all"),  # not a wake prefix
        ("Jarvisville weather", "Jarvisville weather"),
    ],
)
def test_strip_wake_phrase(heard, command):
    assert strip_wake(heard) == command


def test_clean_on_wake_phrase_alone_is_empty():
    assert clean("Hey Jarvis.") == ""


def test_low_confidence_segments_dropped():
    # values measured on a real mic: speech vs text Whisper invents from noise under the prompt
    assert confident(SimpleNamespace(no_speech_prob=0.07, avg_logprob=-0.45))
    assert not confident(SimpleNamespace(no_speech_prob=0.48, avg_logprob=-1.07))
    assert not confident(SimpleNamespace(no_speech_prob=0.58, avg_logprob=-0.2))


def test_hotkey_parse():
    flags, vk = parse_hotkey("ctrl+alt+j")
    assert vk == ord("J") and flags & 0x0002 and flags & 0x0001
    assert parse_hotkey("f9")[1] == 0x78
    for bad in ["j", "ctrl+", "hyper+j", "ctrl+alt+enter"]:
        with pytest.raises(ValueError):
            parse_hotkey(bad)


def test_push_to_talk_acts_like_wake_word():
    handled = []
    a, wake, tts = make(
        ["lock my computer"], lambda t: handled.append(t) or SimpleNamespace(answer="Done.", via="fast")
    )
    threading.Thread(target=a.request_wake).start()
    time.sleep(0.05)
    a.step(SILENCE)
    assert a.state is State.LISTENING
    speak_utterance(a)
    wait_idle(a)
    assert handled == ["lock my computer"]


def test_push_to_talk_ignored_while_confirming():
    a, wake, tts = make([], lambda t: None)
    a.set_state(State.CONFIRMING)
    a.request_wake()
    a.step(SILENCE)
    assert a.state is State.CONFIRMING


def test_listen_audio_waits_longer_for_admin_answers_then_restores():
    a, wake, tts = make([], lambda t: None)
    a.set_state(State.BUSY)
    usual = a.endpointer.cfg.no_speech_timeout_s
    seen = {}

    def worker():
        seen["audio"] = a.listen_audio_once(timeout_s=0.1, no_speech_s=10.0)

    t = threading.Thread(target=worker)
    t.start()
    end = time.time() + 2
    while a.state is not State.CONFIRMING and time.time() < end:
        time.sleep(0.01)
    assert a.endpointer.cfg.no_speech_timeout_s == 10.0
    speak_utterance(a)
    t.join(30)
    assert seen["audio"] is not None
    assert a.endpointer.cfg.no_speech_timeout_s == usual
