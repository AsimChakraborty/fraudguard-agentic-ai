from __future__ import annotations

import hashlib
import math
import re
from pathlib import Path

import pytest
from qdrant_client import QdrantClient

from rag.chunking import chunk_document, load_policy_documents
from rag.ingestion import ingest_directory, ingest_documents
from rag.retrieval import QdrantPolicyRetriever

SAMPLE_DIR = Path(__file__).resolve().parents[2] / "policies" / "sample_policies"


class FakeEmbedder:
    model_name = "fake/test-embedder"

    def __init__(self, dimension: int = 128) -> None:
        self._dimension = dimension
        self.embedded: list[str] = []

    @property
    def dimension(self) -> int:
        return self._dimension

    def embed_texts(self, texts):
        vectors = []
        for text in texts:
            self.embedded.append(text)
            vector = [0.0] * self._dimension
            for token in re.findall(r"[a-z0-9]+", text.lower()):
                index = int(hashlib.sha256(token.encode()).hexdigest(), 16) % self._dimension
                vector[index] += 1.0
            norm = math.sqrt(sum(value * value for value in vector)) or 1.0
            vectors.append([value / norm for value in vector])
        return vectors

    def embed_query(self, text: str):
        return self.embed_texts([text])[0]


def test_chunk_document_retains_source_metadata_and_bounds():
    text = (
        "# Policy Title\n\n"
        "## First Section\n\n"
        "Short paragraph about unusual transaction activity.\n\n"
        "Another paragraph with more detail.\n\n"
        "## Second Section\n\n"
        "Second section body text."
    )
    chunks = chunk_document("policy_demo", text, max_chars=80, overlap_chars=30)

    assert [chunk.section for chunk in chunks] == [
        "First Section",
        "First Section",
        "Second Section",
    ]
    assert all(chunk.document_id == "policy_demo" for chunk in chunks)
    assert all(chunk.page == 1 for chunk in chunks)
    assert [chunk.chunk_index for chunk in chunks] == [0, 1, 2]
    assert all(chunk.chunk_text for chunk in chunks)
    assert all(len(chunk.chunk_text) <= 80 for chunk in chunks)
    assert "unusual transaction activity" in chunks[0].chunk_text
    assert set(chunks[0].chunk_text.split()) & set(chunks[1].chunk_text.split())


def test_chunk_document_tracks_pages_and_overlap():
    long_sentence = " ".join(f"word{index}" for index in range(80))
    text = f"## Section A\n\n{long_sentence}\n\f## Section B\n\nPage two content."
    chunks = chunk_document("policy_pages", text, max_chars=100, overlap_chars=30)

    assert {chunk.page for chunk in chunks} == {1, 2}
    page_one = [chunk for chunk in chunks if chunk.page == 1]
    assert len(page_one) > 1
    assert all(len(chunk.chunk_text) <= 100 for chunk in page_one)
    first_words = set(page_one[0].chunk_text.split())
    second_words = set(page_one[1].chunk_text.split())
    assert first_words & second_words
    page_two = [chunk for chunk in chunks if chunk.page == 2]
    assert page_two[0].section == "Section B"
    assert page_two[0].chunk_text == "Page two content."


def test_chunk_document_rejects_invalid_parameters():
    with pytest.raises(ValueError):
        chunk_document("", "text")
    with pytest.raises(ValueError):
        chunk_document("doc", "text", max_chars=10)
    with pytest.raises(ValueError):
        chunk_document("doc", "text", max_chars=100, overlap_chars=100)


def test_load_policy_documents_loads_sample_policies():
    documents = load_policy_documents(SAMPLE_DIR)
    ids = [document.document_id for document in documents]
    assert ids == [
        "policy_01_unusual_transaction_activity",
        "policy_02_account_takeover_typology",
        "policy_03_investigator_checklist",
    ]
    assert all(document.text.strip() for document in documents)
    with pytest.raises(FileNotFoundError):
        load_policy_documents(SAMPLE_DIR / "missing")


@pytest.fixture
def memory_client() -> QdrantClient:
    return QdrantClient(":memory:")


def test_ingest_directory_is_idempotent_and_retrievable(memory_client: QdrantClient):
    embedder = FakeEmbedder()
    first = ingest_directory(memory_client, embedder, "test_policies", SAMPLE_DIR)
    assert first.documents == 3
    assert first.chunks > 0
    count_first = memory_client.count("test_policies").count

    second = ingest_directory(memory_client, embedder, "test_policies", SAMPLE_DIR)
    assert second.chunks == first.chunks
    assert memory_client.count("test_policies").count == count_first

    retriever = QdrantPolicyRetriever(
        memory_client, embedder, collection_name="test_policies"
    )
    assert retriever.available is True
    passages = retriever.search(
        "unusual transaction activity amount above historical range", top_k=3
    )
    assert 1 <= len(passages) <= 3
    top = passages[0]
    assert top.document_id == "policy_01_unusual_transaction_activity"
    assert top.section == "Unusual transaction activity"
    assert top.page == 1
    assert "transaction" in top.chunk_text.lower()
    assert top.score is not None and 0.0 < top.score <= 1.0
    assert len(retriever.search("any query", top_k=1)) == 1


def test_ingest_documents_replaces_stale_chunks_and_checks_dimension(
    memory_client: QdrantClient,
):
    embedder = FakeEmbedder()
    ingest_documents(
        memory_client,
        embedder,
        "docs",
        [("policy_x", "## Old Section\n\nOld text about wire transfers fraud.")],
    )
    assert memory_client.count("docs").count == 1

    ingest_documents(
        memory_client,
        embedder,
        "docs",
        [
            (
                "policy_x",
                "## New Section\n\nNew text about unusual transaction activity.",
            )
        ],
    )
    assert memory_client.count("docs").count == 1
    points, _ = memory_client.scroll("docs", with_payload=True, limit=10)
    assert points[0].payload["section"] == "New Section"

    with pytest.raises(ValueError):
        ingest_documents(
            memory_client,
            FakeEmbedder(dimension=64),
            "docs",
            [("policy_y", "## Other\n\nText.")],
        )


def test_retriever_reports_unavailable_for_missing_collection_or_down_client(
    memory_client: QdrantClient,
):
    retriever = QdrantPolicyRetriever(
        memory_client, FakeEmbedder(), collection_name="does_not_exist"
    )
    assert retriever.available is False
    assert retriever.search("unusual amount", top_k=3) == []

    class DownClient:
        def collection_exists(self, name: str) -> bool:
            raise ConnectionError("qdrant down")

    down = QdrantPolicyRetriever(DownClient(), FakeEmbedder(), collection_name="x")
    assert down.available is False
    assert down.search("unusual amount", top_k=3) == []
