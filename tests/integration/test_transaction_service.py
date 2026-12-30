from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.core.enums import CaseStatus, PredictionStatus
from app.db.models import (
    AuditEvent,
    InvestigationCase,
    InvestigationReport,
    Prediction,
    Transaction,
)
from app.schemas.report import InvestigationReportSchema
from app.schemas.transaction import TransactionCreate
from app.services import transaction_service
from app.services.transaction_service import DuplicateTransactionConflictError

VALID = {
    "transaction_id": "txn_demo_1001",
    "customer_id": "customer_demo_101",
    "amount": "4500.00",
    "currency": "USD",
    "transaction_timestamp": "2026-12-24T08:00:00Z",
    "merchant_id": "merchant_demo_22",
    "merchant_category": "electronics",
    "payment_channel": "online",
    "country": "US",
    "device_id": "device_demo_77",
}


def _payload(**overrides: object) -> TransactionCreate:
    return TransactionCreate.model_validate({**VALID, **overrides})


def test_submit_persists_transaction(db_session):
    result = transaction_service.submit_transaction(db_session, _payload())
    assert result.created is True
    stored = transaction_service.get_transaction(db_session, "txn_demo_1001")
    assert stored is not None
    assert Decimal(stored.amount) == Decimal("4500.00")
    assert stored.created_at is not None


def test_identical_resubmission_returns_existing_record(db_session):
    first = transaction_service.submit_transaction(db_session, _payload())
    second = transaction_service.submit_transaction(db_session, _payload())
    assert first.created is True
    assert second.created is False
    assert second.transaction.transaction_id == first.transaction.transaction_id
    assert db_session.query(Transaction).count() == 1


def test_resubmission_with_different_values_raises_conflict(db_session):
    transaction_service.submit_transaction(db_session, _payload())
    with pytest.raises(DuplicateTransactionConflictError):
        transaction_service.submit_transaction(db_session, _payload(amount="5000.00"))
    assert db_session.query(Transaction).count() == 1


def test_prediction_lookup_returns_latest(db_session):
    transaction_service.submit_transaction(db_session, _payload())
    assert transaction_service.get_prediction(db_session, "txn_demo_1001") is None

    older = Prediction(
        transaction_id="txn_demo_1001",
        model_name="LightGBM",
        model_version="1.0",
        risk_score=Decimal("0.10000"),
        threshold_version="v1",
        prediction_status=PredictionStatus.SCORED,
        scored_at=datetime(2026, 12, 24, 8, 0, tzinfo=UTC),
    )
    newer = Prediction(
        transaction_id="txn_demo_1001",
        model_name="LightGBM",
        model_version="1.1",
        risk_score=Decimal("0.90000"),
        threshold_version="v1",
        prediction_status=PredictionStatus.SCORED,
        scored_at=datetime(2026, 12, 25, 8, 0, tzinfo=UTC),
    )
    db_session.add_all([newer, older])
    db_session.commit()

    latest = transaction_service.get_prediction(db_session, "txn_demo_1001")
    assert latest is not None
    assert latest.model_version == "1.1"


def test_report_schema_validates_example_shape():
    report = InvestigationReportSchema.model_validate(
        {
            "case_id": "case_demo_1001",
            "transaction_id": "txn_demo_1001",
            "model": {"name": "fraud_classifier", "version": "1.0", "risk_score": 0.94},
            "findings": [
                {
                    "type": "behavioral_deviation",
                    "statement": "The transaction amount is above the synthetic range.",
                    "evidence": ["txn_demo_history_12"],
                }
            ],
            "policy_references": [
                {"document_id": "policy_demo_01", "section": "Unusual transaction activity"}
            ],
            "limitations": ["Automated preliminary investigation, not a final determination."],
            "recommendation": "Human review required",
            "status": "pending_human_review",
        }
    )
    assert report.status is CaseStatus.PENDING_HUMAN_REVIEW


def test_report_schema_requires_evidence_for_findings():
    with pytest.raises(ValidationError):
        InvestigationReportSchema.model_validate(
            {
                "case_id": "case_demo_1001",
                "transaction_id": "txn_demo_1001",
                "model": {"name": "fraud_classifier", "version": "1.0", "risk_score": 0.94},
                "findings": [{"type": "x", "statement": "claim", "evidence": []}],
                "recommendation": "Human review required",
                "status": "pending_human_review",
            }
        )


def test_orm_entities_roundtrip(db_session):
    transaction_service.submit_transaction(db_session, _payload())
    case = InvestigationCase(case_id="case_demo_1001", transaction_id="txn_demo_1001")
    db_session.add(case)
    db_session.flush()
    report = InvestigationReport(
        case_id="case_demo_1001",
        agent_run_id="run_001",
        prompt_version="v1",
        report_json={"case_id": "case_demo_1001"},
    )
    audit = AuditEvent(
        case_id="case_demo_1001",
        transaction_id="txn_demo_1001",
        actor_type="system",
        event_type="case_created",
        event_metadata={"note": "synthetic"},
    )
    db_session.add_all([report, audit])
    db_session.commit()

    stored_case = db_session.query(InvestigationCase).filter_by(case_id="case_demo_1001").one()
    assert stored_case.status is CaseStatus.PENDING_INVESTIGATION
    assert db_session.query(InvestigationReport).count() == 1
    assert db_session.query(AuditEvent).one().event_metadata == {"note": "synthetic"}
