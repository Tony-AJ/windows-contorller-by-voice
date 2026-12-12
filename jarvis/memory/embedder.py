"""Sentence embeddings with bge-small-en-v1.5 (quantized ONNX, 32 MB) on onnxruntime. No PyTorch.

The model is fetched once from the Hugging Face hub into the usual cache. If it cannot
be loaded (offline on first run), callers fall back to keyword search only.
"""

from __future__ import annotations

import os
import threading
from functools import lru_cache

import numpy as np

REPO = "Xenova/bge-small-en-v1.5"
DIM = 384
# bge recommends this prefix for short queries matched against passages
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "


class Embedder:
    name = "bge-small-en-v1.5-q8"
    dim = DIM

    def __init__(self, repo: str = REPO, threads: int | None = None):
        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        import onnxruntime as ort
        from huggingface_hub import hf_hub_download
        from tokenizers import Tokenizer

        def fetch(name: str) -> str:
            try:  # cached copy first: no network call (or warning) on every start
                return hf_hub_download(repo, name, local_files_only=True)
            except Exception:
                return hf_hub_download(repo, name)

        model_path = fetch("onnx/model_quantized.onnx")
        tokenizer_path = fetch("tokenizer.json")
        self.tokenizer = Tokenizer.from_file(tokenizer_path)
        self.tokenizer.enable_truncation(256)
        self.tokenizer.enable_padding()
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads or min(4, os.cpu_count() or 2)
        self.session = ort.InferenceSession(model_path, options, providers=["CPUExecutionProvider"])
        self._inputs = {i.name for i in self.session.get_inputs()}
        self._lock = threading.Lock()

    def embed(self, texts: list[str], batch: int = 64) -> np.ndarray:
        """L2-normalised CLS embeddings, shape (len(texts), 384)."""
        if not texts:
            return np.zeros((0, DIM), np.float32)
        out = []
        for i in range(0, len(texts), batch):
            enc = self.tokenizer.encode_batch(texts[i : i + batch])
            ids = np.array([e.ids for e in enc], np.int64)
            feeds = {"input_ids": ids, "attention_mask": np.array([e.attention_mask for e in enc], np.int64)}
            if "token_type_ids" in self._inputs:
                feeds["token_type_ids"] = np.zeros_like(ids)
            with self._lock:
                hidden = self.session.run(None, feeds)[0]
            out.append(hidden[:, 0])
        vectors = np.concatenate(out).astype(np.float32)
        return vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-9)

    def embed_query(self, text: str) -> np.ndarray:
        return _cached_query(self, text)


@lru_cache(maxsize=512)
def _cached_query(embedder: Embedder, text: str) -> np.ndarray:
    return embedder.embed([QUERY_PREFIX + text])[0]


def try_load() -> Embedder | None:
    try:
        return Embedder()
    except Exception:  # offline first run, missing onnxruntime...
        return None
