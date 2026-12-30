"""Ingest synthetic policy documents into the Qdrant policy knowledge base.

Usage:
    uv run python -m scripts.ingest_policies
    uv run python -m scripts.ingest_policies --directory policies/sample_policies
"""

from __future__ import annotations

import argparse
from pathlib import Path

from qdrant_client import QdrantClient

from app.core.config import PROJECT_ROOT, Settings, get_settings
from rag.embeddings import SentenceTransformerEmbedder
from rag.ingestion import ingest_directory


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Ingest policy documents into Qdrant")
    parser.add_argument(
        "--directory",
        type=Path,
        default=PROJECT_ROOT / "policies" / "sample_policies",
        help="Directory containing .md/.txt policy documents",
    )
    parser.add_argument(
        "--collection",
        default=None,
        help="Qdrant collection name (defaults to QDRANT_COLLECTION)",
    )
    parser.add_argument(
        "--max-chars",
        type=int,
        default=800,
        help="Maximum characters per chunk",
    )
    parser.add_argument(
        "--overlap-chars",
        type=int,
        default=120,
        help="Character overlap target between adjacent chunks",
    )
    parser.add_argument(
        "--recreate-collection",
        action="store_true",
        help="Drop and recreate the Qdrant collection before ingesting",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None, *, settings: Settings | None = None) -> int:
    args = _parse_args(argv)
    resolved = settings or get_settings()
    collection_name = args.collection or resolved.qdrant_collection
    directory: Path = args.directory
    if not directory.is_absolute():
        directory = PROJECT_ROOT / directory

    client = QdrantClient(
        url=resolved.qdrant_url,
        api_key=resolved.qdrant_api_key or None,
        timeout=resolved.qdrant_timeout_seconds,
    )
    try:
        embedder = SentenceTransformerEmbedder(resolved.embedding_model)
        report = ingest_directory(
            client,
            embedder,
            collection_name,
            directory,
            max_chars=args.max_chars,
            overlap_chars=args.overlap_chars,
            recreate_collection=args.recreate_collection,
        )
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            close()

    print(
        f"ingested {report.documents} document(s) as {report.chunks} chunk(s) "
        f"into Qdrant collection '{report.collection_name}'"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
