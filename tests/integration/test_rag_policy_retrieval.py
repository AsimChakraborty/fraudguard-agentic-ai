from __future__ import annotations

import hashlib
import math
import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from qdrant_client import QdrantClient
from qdrant_client.models import FieldCondition, Filter, MatchValue

from agents.graph import run_investigation_graph
from agents.tools import (
    SearchFraudPoliciesTool,
    ToolContext,
    execute_tool,
    policy_evidence_ref,
)
from app.core.enums import CaseStatus, PredictionStatus, Role
from app.core.security import Principal
from app.db.models import InvestigationReport, Prediction
from app.schemas.report import InvestigationReportSchema
from app.schemas.transaction import TransactionCreate
from app.services import case_service, transaction_service
from rag.ingestion import ingest_directory
from rag.retrieval import QdrantPolicyRetriever

SAMPLE_DIR = Path(__file__).resolve().parents[2] / "policies" / "sample_policies"

TARGET = {
    "transaction_id": "txn_rag_1001",
    "customer_id": "customer_rag_101",
    "amount": "4500.00",
    "currency": "USD",
    "transaction_timestamp": "2026-12-24T08:00:00Z",
    "merchant_id": "merchant_rag_22",
    "merchant_category": "electronics",
    "payment_channel": "online",
    "country": "US",
    "device_id": "device_rag_77",
}

BASELINES = [
    {
        "transaction_id": "txn_rag_hist_001",
        "amount": "10.00",
        "transaction_timestamp": "2026-12-20T08:00:00Z",
        "merchant_id": "merchant_hist_1",
        "merchant_category": "groceries",
        "payment_channel": "pos",
        "country": "CA",
        "device_id": "device_hist_1",
    },
    {
        "transaction_id": "txn_rag_hist_002",
        "amount": "20.00",
        "transaction_timestamp": "2026-12-22T08:00:00Z",
        "merchant_id": "merchant_hist_2",
        "merchant_category": "groceries",
        "payment_channel": "pos",
        "country": "CA",
        "device_id": "device_hist_2",
    },
    {
        "transaction_id": "txn_rag_hist_003",
        "amount": "30.00",
        "transaction_timestamp": "2026-12-23T08:00:00Z",
        "merchant_id": "merchant_hist_3",
        "merchant_category": "groceries",
        "payment_channel": "pos",
        "country": "CA",
        "device_id": "device_hist_3",
    },
]


class FakeEmbedder:
    model_name = "fake/test-embedder"

    def __init__(self, dimension: int = 128) -> None:
        self._dimension = dimension

    @property
    def dimension(self) -> int:
        return self._dimension

    def embed_texts(self, texts):
        vectors = []
        for text in texts:
            vector = [0.0] * self._dimension
            for token in re.findall(r"[a-z0-9]+", text.lower()):
                index = int(hashlib.sha256(token.encode()).hexdigest(), 16) % self._dimension
                vector[index] += 1.0
            norm = math.sqrt(sum(value * value for value in vector)) or 1.0
            vectors.append([value / norm for value in vector])
        return vectors

    def embed_query(self, text: str):
        return self.embed_texts([text])[0]


class ScriptedLLM:
    def __init__(self, response: dict) -> None:
        self._response = response
        self.calls = 0

    def complete_json(self, *, system: str, user: str) -> dict:
        self.calls += 1
        return dict(self._response)


def _seed_case(db) -> str:
    payload = {**TARGET, "customer_id": TARGET["customer_id"]}
    transaction_service.submit_transaction(db, TransactionCreate.model_validate(payload))
    for baseline in BASELINES:
        transaction_service.submit_transaction(
            db, TransactionCreate.model_validate({**payload, **baseline})
        )
    db.add(
        Prediction(
            transaction_id=TARGET["transaction_id"],
            model_name="LightGBM",
            model_version="1.0",
            risk_score=Decimal("0.94000"),
            threshold_version="v1",
            prediction_status=PredictionStatus.SCORED,
            scored_at=datetime(2026, 12, 24, 8, 0, 5, tzinfo=UTC),
        )
    )
    db.commit()
    case, _ = case_service.get_or_create_investigation_case(db, TARGET["transaction_id"])
    return case.case_id


def test_report_policy_references_resolve_to_qdrant_chunks(db_session):
    client = QdrantClient(":memory:")
    embedder = FakeEmbedder()
    ingest_directory(client, embedder, "policies", SAMPLE_DIR)
    retriever = QdrantPolicyRetriever(client, embedder, collection_name="policies")
    case_id = _seed_case(db_session)

    expected = retriever.search(
        "fraud investigation unusual transaction activity electronics online US",
        top_k=5,
    )
    assert expected
    passage = expected[0]
    response = {
        "observed_facts": [],
        "findings": [],
        "hypotheses": [],
        "limitations": ["Synthetic data only."],
        "missing_evidence": [],
        "recommendation": "Human review required",
        "policy_references": [
            {
                "document_id": passage.document_id,
                "section": passage.section,
                "page": passage.page,
            }
        ],
    }

    state = run_investigation_graph(
        db_session,
        case_id=case_id,
        llm=ScriptedLLM(response),
        policy_retriever=retriever,
    )
    report = InvestigationReportSchema.model_validate(state["report"])

    assert [ref.document_id for ref in report.policy_references] == [passage.document_id]
    assert report.policy_references[0].section == passage.section
    assert report.policy_references[0].page == passage.page
    assert not any("Policy knowledge base" in item for item in report.missing_evidence)

    policy_call = next(
        call for call in state["tool_calls"] if call["tool"] == "search_fraud_policies"
    )
    assert policy_call["status"] == "ok"
    policy_evidence = [
        ref for ref in state["evidence_ids"] if ref.startswith("policy:")
    ]
    assert policy_evidence

    payload = report.policy_references[0]
    stored, _ = client.scroll(
        "policies",
        scroll_filter=Filter(
            must=[
                FieldCondition(
                    key="document_id", match=MatchValue(value=payload.document_id)
                ),
                FieldCondition(key="section", match=MatchValue(value=payload.section)),
            ]
        ),
        with_payload=True,
        limit=10,
    )
    assert stored
    assert stored[0].payload["document_id"] == payload.document_id
    assert stored[0].payload["section"] == payload.section

    db_session.expire_all()
    stored_report = db_session.query(InvestigationReport).one()
    assert stored_report.report_json["policy_references"][0]["document_id"] == payload.document_id
    assert case_service.get_case(db_session, case_id).status is CaseStatus.PENDING_HUMAN_REVIEW


def test_search_fraud_policies_tool_uses_qdrant_retriever(db_session):
    client = QdrantClient(":memory:")
    embedder = FakeEmbedder()
    ingest_directory(client, embedder, "tool_policies", SAMPLE_DIR)
    retriever = QdrantPolicyRetriever(
        client, embedder, collection_name="tool_policies"
    )
    ctx = ToolContext(
        db=db_session,
        principal=Principal(subject="agent:test", role=Role.INVESTIGATOR),
        policy_retriever=retriever,
    )
    result = execute_tool(
        SearchFraudPoliciesTool(),
        {"query": "unusual transaction activity amount anomaly", "top_k": 2},
        ctx,
    )
    assert result["available"] is True
    assert result["note"] is None
    assert 1 <= len(result["passages"]) <= 2
    passage = result["passages"][0]
    assert passage["document_id"]
    assert passage["evidence_ref"] == policy_evidence_ref(
        passage["document_id"], passage["section"]
    )
    assert passage["chunk_text"]
