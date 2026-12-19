"""Speaker verification: is this the owner's voice? Local only (WeSpeaker ResNet34, ONNX, 26.5 MB).

The voiceprint is the average of the enrollment recordings' embeddings, stored in .jarvis/voice/voiceprint.npz.
A voice match alone never unlocks anything: admin actions also need a fresh random challenge phrase (against
replayed recordings) and the typed password. See docs/adr/0015.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

REPO = "Wespeaker/wespeaker-voxceleb-resnet34-LM"
MODEL_FILE = "voxceleb_resnet34_LM.onnx"
SAMPLE_RATE = 16000
DEFAULT_THRESHOLD = 0.5  # cosine similarity to the voiceprint; WeSpeaker's equal-error point on VoxCeleb is lower


def model_path(download: bool = True) -> Path:
    from huggingface_hub import hf_hub_download

    try:
        return Path(hf_hub_download(REPO, MODEL_FILE, local_files_only=True))
    except Exception:
        if not download:
            raise
        return Path(hf_hub_download(REPO, MODEL_FILE))


def trim_silence(audio: np.ndarray, frame: int = 400, floor: float = 0.1) -> np.ndarray:
    """Drop leading/trailing frames much quieter than the loudest part (silence before and after the line)."""
    if len(audio) < frame * 3:
        return audio
    frames = len(audio) // frame
    energy = np.sqrt(np.mean(audio[: frames * frame].reshape(frames, frame) ** 2, axis=1))
    loud = np.where(energy >= floor * energy.max())[0]
    if not len(loud):
        return audio
    return audio[max(0, (loud[0] - 2) * frame) : min(len(audio), (loud[-1] + 3) * frame)]


def fbank(audio: np.ndarray) -> np.ndarray:
    """80-bin Kaldi filterbank with mean normalisation, as WeSpeaker computes it (int16 scale, no dither)."""
    import kaldi_native_fbank as knf

    opts = knf.FbankOptions()
    opts.frame_opts.samp_freq = SAMPLE_RATE
    opts.frame_opts.dither = 0.0
    opts.frame_opts.frame_length_ms = 25
    opts.frame_opts.frame_shift_ms = 10
    opts.frame_opts.window_type = "hamming"
    opts.mel_opts.num_bins = 80
    opts.energy_floor = 0.0
    computer = knf.OnlineFbank(opts)
    computer.accept_waveform(SAMPLE_RATE, (audio * 32768.0).astype(np.float32).tolist())
    computer.input_finished()
    feats = np.array([computer.get_frame(i) for i in range(computer.num_frames_ready)], dtype=np.float32)
    return feats - feats.mean(axis=0, keepdims=True)


class SpeakerModel:
    def __init__(self, path: Path | None = None):
        import onnxruntime as ort

        self.session = ort.InferenceSession(str(path or model_path()), providers=["CPUExecutionProvider"])

    def embed(self, audio: np.ndarray) -> np.ndarray:
        audio = trim_silence(np.asarray(audio, dtype=np.float32))
        if len(audio) < SAMPLE_RATE // 2:
            raise ValueError("not enough speech to recognise a voice")
        feats = fbank(audio)[None, :, :]
        vec = self.session.run(None, {"feats": feats})[0][0]
        return vec / (np.linalg.norm(vec) + 1e-9)


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9))


class Voiceprint:
    def __init__(self, mean: np.ndarray, clips: np.ndarray, threshold: float = DEFAULT_THRESHOLD):
        self.mean = mean / (np.linalg.norm(mean) + 1e-9)
        self.clips = clips
        self.threshold = threshold

    @classmethod
    def from_embeddings(cls, embeddings: list[np.ndarray], threshold: float = DEFAULT_THRESHOLD) -> Voiceprint:
        if len(embeddings) < 5:
            raise ValueError("at least 5 recordings are needed for a reliable voiceprint")
        clips = np.stack(embeddings)
        return cls(clips.mean(axis=0), clips, threshold)

    def self_scores(self) -> list[float]:
        """Each recording against the voiceprint built from the others: how well the owner matches himself."""
        out = []
        for i in range(len(self.clips)):
            rest = np.delete(self.clips, i, axis=0).mean(axis=0)
            out.append(cosine(self.clips[i], rest))
        return out

    def score(self, embedding: np.ndarray) -> float:
        return cosine(embedding, self.mean)

    def matches(self, embedding: np.ndarray) -> tuple[bool, float]:
        s = self.score(embedding)
        return s >= self.threshold, s

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez(path, mean=self.mean, clips=self.clips, threshold=np.array(self.threshold))

    @classmethod
    def load(cls, path: Path) -> Voiceprint:
        data = np.load(path)
        return cls(data["mean"], data["clips"], float(data["threshold"]))
