"""Ingest policy documents into Qdrant with deterministic, idempotent points."""

from __future__ import annotations

import hashlib
import logging
import uuid
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    MatchValue,
    PointStruct,
    VectorParams,
)

from rag.chunking import (
    DEFAULT_MAX_CHARS,
    DEFAULT_OVERLAP_CHARS,
    PolicyChunk,
    chunk_document,
    load_policy_documents,
)
from rag.embeddings import Embedder

POINT_NAMESPACE = uuid.UUID("6f1c2b0e-4f8e-4f4e-9a4e-6c1a2f0d7b11")
logger = logging.getLogger(__name__)
EMBED_BATCH_SIZE = 64
UPSERT_BATCH_SIZE = 64


@dataclass(frozen=True, slots=True)
class IngestReport:
    """Summary of one ingestion run."""

    documents: int
    chunks: int
    collection_name: str


def _point_id(chunk: PolicyChunk) -> str:
    digest = hashlib.sha256(chunk.chunk_text.encode("utf-8")).hexdigest()[:16]
    key = f"fraudguard:policy:{chunk.document_id}:{chunk.chunk_index}:{digest}"
    return str(uuid.uuid5(POINT_NAMESPACE, key))


def _collection_dimension(info: Any) -> int | None:
    vectors = getattr(getattr(info, "config", None), "params", None)
    vectors = getattr(vectors, "vectors", None)
    size = getattr(vectors, "size", None)
    return int(size) if isinstance(size, int) else None


def ensure_collection(client: Any, collection_name: str, dimension: int) -> None:
    """Create a cosine collection or validate an existing one's dimension."""
    if dimension < 1:
        raise ValueError("embedding dimension must be positive")
    if not client.collection_exists(collection_name):
        client.create_collection(
            collection_name=collection_name,
            vectors_config=VectorParams(size=dimension, distance=Distance.COSINE),
        )
        return
    existing = _collection_dimension(client.get_collection(collection_name))
    if existing is not None and existing != dimension:
        raise ValueError(
            f"collection {collection_name!r} has dimension {existing}, "
            f"expected {dimension}"
        )


def _ensure_document_index(client: Any, collection_name: str) -> None:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            client.create_payload_index(
                collection_name=collection_name,
                field_name="document_id",
                field_schema="keyword",
            )
    except Exception as exc:
        # Payload indexes are an optimization; local/test clients may not support them.
        logger.debug(
            "skipping payload index creation for %s: %s",
            collection_name,
            type(exc).__name__,
        )


def _delete_document_points(client: Any, collection_name: str, document_id: str) -> None:
    client.delete(
        collection_name=collection_name,
        points_selector=Filter(
            must=[
                FieldCondition(
                    key="document_id",
                    match=MatchValue(value=document_id),
                )
            ]
        ),
        wait=True,
    )


def _embedding_text(chunk: PolicyChunk) -> str:
    if chunk.section:
        return f"{chunk.section}\n\n{chunk.chunk_text}"
    return chunk.chunk_text


def _embed_chunks(embedder: Embedder, chunks: list[PolicyChunk]) -> list[list[float]]:
    vectors: list[list[float]] = []
    for start in range(0, len(chunks), EMBED_BATCH_SIZE):
        batch = chunks[start : start + EMBED_BATCH_SIZE]
        batch_vectors = embedder.embed_texts([_embedding_text(chunk) for chunk in batch])
        if len(batch_vectors) != len(batch):
            raise RuntimeError(
                "embedder returned a different number of vectors than input chunks"
            )
        vectors.extend(batch_vectors)
    return vectors


def _point_struct(
    chunk: PolicyChunk, vector: list[float], embedding_model: str
) -> PointStruct:
    return PointStruct(
        id=_point_id(chunk),
        vector=vector,
        payload={
            "document_id": chunk.document_id,
            "section": chunk.section,
            "page": chunk.page,
            "chunk_index": chunk.chunk_index,
            "chunk_text": chunk.chunk_text,
            "embedding_model": embedding_model,
        },
    )


def ingest_documents(
    client: Any,
    embedder: Embedder,
    collection_name: str,
    documents: list[tuple[str, str]],
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
    overlap_chars: int = DEFAULT_OVERLAP_CHARS,
    recreate_collection: bool = False,
) -> IngestReport:
    """Chunk, embed, and upsert policy documents into Qdrant idempotently."""
    if recreate_collection and client.collection_exists(collection_name):
        client.delete_collection(collection_name)
    ensure_collection(client, collection_name, embedder.dimension)
    _ensure_document_index(client, collection_name)

    total_chunks = 0
    for document_id, text in documents:
        chunks = chunk_document(
            document_id,
            text,
            max_chars=max_chars,
            overlap_chars=overlap_chars,
        )
        total_chunks += len(chunks)
        _delete_document_points(client, collection_name, document_id)
        if not chunks:
            continue
        vectors = _embed_chunks(embedder, chunks)
        if vectors and len(vectors[0]) != embedder.dimension:
            raise ValueError(
                f"embedder returned dimension {len(vectors[0])}, "
                f"expected {embedder.dimension}"
            )
        points = [
            _point_struct(chunk, vector, embedder.model_name)
            for chunk, vector in zip(chunks, vectors, strict=True)
        ]
        for start in range(0, len(points), UPSERT_BATCH_SIZE):
            client.upsert(
                collection_name=collection_name,
                points=points[start : start + UPSERT_BATCH_SIZE],
                wait=True,
            )
    return IngestReport(
        documents=len(documents),
        chunks=total_chunks,
        collection_name=collection_name,
    )


def ingest_directory(
    client: Any,
    embedder: Embedder,
    collection_name: str,
    directory: Path,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
    overlap_chars: int = DEFAULT_OVERLAP_CHARS,
    recreate_collection: bool = False,
) -> IngestReport:
    """Load policy files from a directory and ingest them into Qdrant."""
    documents = load_policy_documents(directory)
    return ingest_documents(
        client,
        embedder,
        collection_name,
        [(document.document_id, document.text) for document in documents],
        max_chars=max_chars,
        overlap_chars=overlap_chars,
        recreate_collection=recreate_collection,
    )
