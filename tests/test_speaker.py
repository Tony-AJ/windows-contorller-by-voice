"""Speaker verification and voice enrollment, without the microphone or the model download."""

import numpy as np
import pytest

from jarvis.security.speaker import Voiceprint, cosine, trim_silence
from jarvis.voice import enroll


def unit(v):
    v = np.asarray(v, dtype=np.float32)
    return v / np.linalg.norm(v)


def test_trim_silence_drops_quiet_edges():
    tone = 0.3 * np.sin(np.linspace(0, 400 * np.pi, 16000)).astype(np.float32)
    audio = np.concatenate([np.zeros(16000, np.float32), tone, np.zeros(16000, np.float32)])
    trimmed = trim_silence(audio)
    assert 16000 <= len(trimmed) < 20000


def test_voiceprint_needs_five_recordings():
    with pytest.raises(ValueError):
        Voiceprint.from_embeddings([unit([1, 0, 0])] * 4)


def test_voiceprint_matches_owner_and_rejects_other(tmp_path):
    rng = np.random.default_rng(0)
    owner = unit(rng.normal(size=256))
    clips = [unit(owner + 0.03 * rng.normal(size=256)) for _ in range(6)]
    vp = Voiceprint.from_embeddings(clips, threshold=0.6)
    assert vp.matches(unit(owner + 0.03 * rng.normal(size=256)))[0]
    assert not vp.matches(unit(rng.normal(size=256)))[0]
    vp.save(tmp_path / "vp.npz")
    again = Voiceprint.load(tmp_path / "vp.npz")
    assert again.threshold == pytest.approx(0.6)
    assert cosine(again.mean, vp.mean) == pytest.approx(1.0)
    assert all(s > 0.6 for s in vp.self_scores())


def test_threshold_stays_in_safe_range():
    assert enroll.calibrated_threshold([0.9, 0.9, 0.91]) == pytest.approx(0.70)  # never above the ceiling
    assert enroll.calibrated_threshold([0.3, 0.9, 0.5, 0.8]) == pytest.approx(0.55)  # never below the floor


def test_check_rejects_bad_recordings():
    sr = enroll.SAMPLE_RATE
    assert enroll.check(np.zeros(sr * 3, np.float32))  # silence
    assert enroll.check(0.2 * np.ones(sr // 2, np.float32))  # too short
    assert enroll.check(np.ones(sr * 3, np.float32))  # clipped
    ok = 0.2 * np.sin(np.linspace(0, 2000 * np.pi, sr * 3)).astype(np.float32)
    assert enroll.check(ok) is None


def test_enroll_from_mic_saves_good_takes_and_retries_bad(tmp_path):
    sr = enroll.SAMPLE_RATE
    good = 0.2 * np.sin(np.linspace(0, 2000 * np.pi, sr * 3)).astype(np.float32)
    takes = iter([np.zeros(sr * 3, np.float32)] + [good] * len(enroll.PHRASES))
    files = enroll.enroll_from_mic(tmp_path, input_fn=lambda *_: "", out=lambda *_: None,
                                   recorder=lambda *_: next(takes))
    assert len(files) == len(enroll.PHRASES)
    assert all(f.exists() and f.parent == enroll.voice_dir(tmp_path) for f in files)
    assert np.allclose(enroll.load_audio(files[0]), good, atol=1e-3)


def test_build_voiceprint_with_fake_model(tmp_path):
    rng = np.random.default_rng(1)
    owner = unit(rng.normal(size=256))

    class FakeModel:
        def embed(self, audio):
            return unit(owner + 0.03 * rng.normal(size=256))

    files = []
    for i in range(6):
        f = tmp_path / f"voice{i:02d}.wav"
        enroll.save_wav(f, 0.2 * np.ones(16000, np.float32))
        files.append(f)
    lines = []
    vp = enroll.build_voiceprint(tmp_path, files, model=FakeModel(), out=lines.append)
    assert (enroll.voice_dir(tmp_path) / "voiceprint.npz").exists()
    assert 0.55 <= vp.threshold <= 0.70
    assert "pass mark" in lines[0]
