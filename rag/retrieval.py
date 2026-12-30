"""Qdrant-backed policy retrieval implementing the agent's PolicyRetriever."""

from __future__ import annotations

import logging
from typing import Any

from agents.tools.policies import PolicyPassage
from rag.embeddings import Embedder, SentenceTransformerEmbedder

logger = logging.getLogger(__name__)


class QdrantPolicyRetriever:
    """Search indexed policy chunks in Qdrant and return traceable passages."""

    def __init__(
        self,
        client: Any,
        embedder: Embedder,
        *,
        collection_name: str = "fraudguard_policies",
        timeout_seconds: float = 5.0,
    ) -> None:
        self._client = client
        self._embedder = embedder
        self._collection_name = collection_name
        self._timeout_seconds = timeout_seconds

    @classmethod
    def from_settings(cls, settings: Any) -> QdrantPolicyRetriever:
        """Build a retriever from application settings."""
        from qdrant_client import QdrantClient

        client = QdrantClient(
            url=settings.qdrant_url,
            api_key=settings.qdrant_api_key or None,
            timeout=settings.qdrant_timeout_seconds,
        )
        return cls(
            client,
            SentenceTransformerEmbedder(settings.embedding_model),
            collection_name=settings.qdrant_collection,
            timeout_seconds=settings.qdrant_timeout_seconds,
        )

    @property
    def collection_name(self) -> str:
        return self._collection_name

    @property
    def available(self) -> bool:
        """True only when the Qdrant collection is reachable and present."""
        try:
            return bool(self._client.collection_exists(self._collection_name))
        except Exception as exc:
            logger.debug(
                "Qdrant collection check failed for %s: %s",
                self._collection_name,
                type(exc).__name__,
            )
            return False

    def search(self, query: str, *, top_k: int) -> list[PolicyPassage]:
        """Return the top-k most similar policy chunks, bounded by ``top_k``."""
        query = query.strip()
        if not query:
            return []
        if top_k < 1:
            raise ValueError("top_k must be at least 1")
        if not self.available:
            return []
        vector = self._embedder.embed_query(query)
        response = self._client.query_points(
            collection_name=self._collection_name,
            query=vector,
            limit=top_k,
            with_payload=True,
            with_vectors=False,
            timeout=self._timeout_seconds,
        )
        points = getattr(response, "points", response) or []
        passages: list[PolicyPassage] = []
        for point in points:
            payload = getattr(point, "payload", None) or {}
            document_id = payload.get("document_id")
            if not isinstance(document_id, str) or not document_id:
                continue
            section = payload.get("section")
            page = payload.get("page")
            score = getattr(point, "score", None)
            passages.append(
                PolicyPassage(
                    document_id=document_id,
                    section=str(section) if section is not None else None,
                    page=int(page) if isinstance(page, int) and page >= 1 else None,
                    chunk_text=str(payload.get("chunk_text", "")),
                    score=float(score) if isinstance(score, (int, float)) else None,
                )
            )
        return passages
