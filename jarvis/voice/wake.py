"""Wake word: openWakeWord's pretrained "hey jarvis" model, local and low CPU."""

from __future__ import annotations

import numpy as np


class WakeWord:
    def __init__(self, model_name: str = "hey_jarvis", threshold: float = 0.5, patience: int = 1):
        from openwakeword import utils
        from openwakeword.model import Model

        utils.download_models(model_names=[model_name])  # no-op when present (~1 MB)
        self.model = Model(wakeword_models=[model_name], inference_framework="onnx")
        self.key = next(iter(self.model.models))
        self.threshold = threshold
        self.patience = patience  # consecutive frames over threshold; >1 trades latency for fewer false wakes
        self._hits = 0
        self.last_score = 0.0

    def detect(self, frame: np.ndarray) -> bool:
        score = float(self.model.predict(frame)[self.key])
        self.last_score = score
        self._hits = self._hits + 1 if score >= self.threshold else 0
        if self._hits >= self.patience:
            self.reset()
            return True
        return False

    def reset(self) -> None:
        self._hits = 0
        self.model.reset()
