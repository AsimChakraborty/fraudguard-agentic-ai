"""Embedding adapters for the policy knowledge base (FR-06)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol


class Embedder(Protocol):
    """Minimal embedding interface used by ingestion and retrieval."""

    model_name: str

    @property
    def dimension(self) -> int: ...

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class SentenceTransformerEmbedder:
    """Lazy Sentence Transformers embedder (requires the optional `rag` extra)."""

    def __init__(
        self,
        model_name: str,
        *,
        device: str | None = None,
        batch_size: int = 32,
    ) -> None:
        self.model_name = model_name
        self._device = device
        self._batch_size = batch_size
        self._model: Any | None = None
        self._dimension: int | None = None

    def _load(self) -> Any:
        if self._model is None:
            try:
                from sentence_transformers import SentenceTransformer
            except ImportError as exc:  # pragma: no cover - dependency guidance
                raise RuntimeError(
                    "sentence-transformers is not installed; run `uv sync --extra rag`"
                ) from exc
            self._model = SentenceTransformer(self.model_name, device=self._device)
            dimension = self._model.get_sentence_embedding_dimension()
            if not isinstance(dimension, int) or dimension < 1:
                raise RuntimeError(
                    f"embedding model returned an invalid dimension: {dimension!r}"
                )
            self._dimension = dimension
        return self._model

    @property
    def dimension(self) -> int:
        if self._dimension is None:
            self._load()
        assert self._dimension is not None
        return self._dimension

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        model = self._load()
        vectors = model.encode(
            list(texts),
            batch_size=self._batch_size,
            normalize_embeddings=True,
            show_progress_bar=False,
        )
        return [[float(value) for value in vector] for vector in vectors]

    def embed_query(self, text: str) -> list[float]:
        vectors = self.embed_texts([text])
        if not vectors:
            raise ValueError("query text is required")
        return vectors[0]
