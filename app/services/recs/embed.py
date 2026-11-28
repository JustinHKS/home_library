"""Text embeddings for semantic matching.

Production uses BAAI/bge-small-en-v1.5 through fastembed (ONNX Runtime, CPU-only, ~64 MB,
384 dimensions): small enough for a Raspberry Pi, and good at matching a question to book
descriptions by meaning ("a hopeful book about grief" → books about loss and healing).
It is *not* a chatbot: it only turns text into vectors whose dot product measures similarity.

The model is baked into the Docker image at build time (no download at runtime). Tests use
`HashingEmbedder`, a deterministic bag-of-words stand-in, so they need neither the model nor
the network.
"""

import hashlib
import logging
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

import numpy as np
from numpy.typing import NDArray

from app.services.recs.text import tokens

logger = logging.getLogger(__name__)

Vector = NDArray[np.float32]
DEFAULT_MODEL = "BAAI/bge-small-en-v1.5"


class Embedder(Protocol):
    name: str
    dims: int

    def embed_documents(self, texts: Sequence[str]) -> list[Vector]: ...

    def embed_query(self, text: str) -> Vector: ...


def _normalize(v: NDArray[np.floating]) -> Vector:
    norm = float(np.linalg.norm(v))
    return (v / norm).astype(np.float32) if norm else v.astype(np.float32)


class FastEmbedEmbedder:
    def __init__(self, model: str = DEFAULT_MODEL, cache_dir: Path | None = None) -> None:
        from fastembed import TextEmbedding  # imported lazily: heavy, and optional in tests

        self.name = model
        self._model = TextEmbedding(model, cache_dir=str(cache_dir) if cache_dir else None)
        self._lock = threading.Lock()  # ONNX sessions are shared; keep calls serialised
        self.dims = len(self.embed_query("probe"))

    def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
        with self._lock:
            return [
                _normalize(np.asarray(v)) for v in self._model.embed(list(texts), batch_size=32)
            ]

    def embed_query(self, text: str) -> Vector:
        # bge models expect the "query" variant (an instruction prefix) for search queries.
        with self._lock:
            return _normalize(np.asarray(next(iter(self._model.query_embed([text])))))


class HashingEmbedder:
    """Deterministic stand-in for tests: hashed bag of stemmed words, L2-normalised."""

    name = "hashing-test"
    dims = 256

    def _vec(self, text: str) -> Vector:
        v = np.zeros(self.dims, dtype=np.float32)
        for tok in tokens(text):
            v[int(hashlib.md5(tok.encode()).hexdigest(), 16) % self.dims] += 1.0  # noqa: S324
        return _normalize(v)

    def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> Vector:
        return self._vec(text)


_lock = threading.Lock()
_loaded: dict[str, Embedder | None] = {}


def load_embedder(model: str, cache_dir: Path | None, *, wait: bool = True) -> Embedder | None:
    """Load the model once per process. Returns None (keyword-only mode) if it can't load.

    With `wait=False`, returns None instead of blocking while another thread is loading it.
    """
    key = f"{model}@{cache_dir}"
    if key in _loaded:
        return _loaded[key]
    if not _lock.acquire(blocking=wait):
        return None
    try:
        if key not in _loaded:
            try:
                _loaded[key] = FastEmbedEmbedder(model, cache_dir)
                logger.info("Loaded embedding model %s", model)
            except Exception:  # missing model files, no network in dev, unsupported CPU…
                logger.exception("Embedding model unavailable; recommendations use keywords only")
                _loaded[key] = None
        return _loaded[key]
    finally:
        _lock.release()


def to_bytes(v: Vector) -> bytes:
    return v.astype(np.float32).tobytes()


def from_bytes(data: bytes) -> Vector:
    return np.frombuffer(data, dtype=np.float32)
