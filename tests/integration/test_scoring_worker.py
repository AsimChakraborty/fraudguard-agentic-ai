from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest

from app.core.config import Settings
from app.core.enums import CaseStatus
from app.core.thresholds import RiskBand, ThresholdConfig
from app.db.models import AuditEvent, InvestigationCase, Prediction
from app.messaging.messages import build_scoring_job
from app.messaging.queues import ATTEMPT_HEADER, RETRY_EXCHANGE
from app.schemas.transaction import TransactionCreate
from app.services import case_service, transaction_service
from app.services.model_loader import FraudScorer, ModelScoringError
from workers.scoring_worker import (
    PermanentJobError,
    handle_scoring_delivery,
    process_scoring_job,
)

pytestmark = pytest.mark.ml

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


def _thresholds(low_max: float, investigation_min: float, version: str = "test") -> ThresholdConfig:
    return ThresholdConfig(
        version=version,
        status="test",
        low_max=low_max,
        investigation_min=investigation_min,
    )


@pytest.fixture(scope="module")
def scorer() -> FraudScorer:
    return FraudScorer.from_settings(Settings(_env_file=None))


def _submit(db_session, **overrides) -> None:
    transaction_service.submit_transaction(
        db_session, TransactionCreate.model_validate({**VALID, **overrides})
    )


def test_process_scores_and_persists_prediction(db_session, scorer, fake_publisher):
    _submit(db_session)
    result = process_scoring_job(
        db_session,
        scorer=scorer,
        thresholds=_thresholds(1.0, 1.0),
        publisher=fake_publisher,
        transaction_id="txn_demo_1001",
        correlation_id="corr-1",
    )

    assert result.created_prediction is True
    assert result.risk_band is RiskBand.NORMAL
    assert result.case is None
    assert fake_publisher.investigation_jobs == []

    prediction = db_session.query(Prediction).one()
    assert prediction.transaction_id == "txn_demo_1001"
    assert prediction.model_name == scorer.model_name
    assert prediction.model_version == scorer.model_version
    assert prediction.threshold_version == "test"
    assert prediction.prediction_status.value == "scored"
    assert 0.0 <= float(prediction.risk_score) <= 1.0
    assert prediction.scored_at is not None


def test_monitoring_band_persists_prediction_without_case(db_session, scorer, fake_publisher):
    _submit(db_session)
    result = process_scoring_job(
        db_session,
        scorer=scorer,
        thresholds=_thresholds(0.0, 1.0),
        publisher=fake_publisher,
        transaction_id="txn_demo_1001",
    )
    assert result.risk_band is RiskBand.MONITORING
    assert result.case is None
    assert db_session.query(InvestigationCase).count() == 0
    assert fake_publisher.investigation_jobs == []


def test_investigation_band_creates_case_and_publishes_job(db_session, scorer, fake_publisher):
    _submit(db_session)
    result = process_scoring_job(
        db_session,
        scorer=scorer,
        thresholds=_thresholds(0.0, 0.0),
        publisher=fake_publisher,
        transaction_id="txn_demo_1001",
        correlation_id="corr-1",
    )

    assert result.risk_band is RiskBand.INVESTIGATION
    assert result.created_case is True
    assert result.case is not None
    assert result.case.case_id == case_service.make_case_id("txn_demo_1001")
    assert result.case.status is CaseStatus.PENDING_INVESTIGATION

    stored_case = db_session.query(InvestigationCase).one()
    assert stored_case.case_id == result.case.case_id
    assert stored_case.transaction_id == "txn_demo_1001"
    assert fake_publisher.investigation_jobs == [
        {"case_id": stored_case.case_id, "correlation_id": "corr-1"}
    ]


def test_scoring_records_prediction_and_case_audit_events(db_session, scorer, fake_publisher):
    _submit(db_session)
    result = process_scoring_job(
        db_session,
        scorer=scorer,
        thresholds=_thresholds(0.0, 0.0),
        publisher=fake_publisher,
        transaction_id="txn_demo_1001",
        correlation_id="corr-audit-1",
    )
    events = (
        db_session.query(AuditEvent)
        .filter(AuditEvent.event_type.in_(["prediction_scored", "case_created"]))
        .all()
    )
    by_type = {event.event_type: event for event in events}
    assert set(by_type) == {"prediction_scored", "case_created"}
    prediction_event = by_type["prediction_scored"]
    assert prediction_event.transaction_id == "txn_demo_1001"
    assert prediction_event.case_id == result.case.case_id
    assert prediction_event.actor_type == "system"
    metadata = prediction_event.event_metadata
    assert metadata["model_name"] == scorer.model_name
    assert metadata["model_version"] == scorer.model_version
    assert metadata["threshold_version"] == "test"
    assert metadata["risk_band"] == "investigation"
    assert metadata["correlation_id"] == "corr-audit-1"
    assert 0.0 <= metadata["risk_score"] <= 1.0
    case_event = by_type["case_created"]
    assert case_event.case_id == result.case.case_id
    assert case_event.transaction_id == "txn_demo_1001"


def test_duplicate_delivery_is_idempotent(db_session, scorer, fake_publisher):
    _submit(db_session)
    thresholds = _thresholds(0.0, 0.0)
    first = process_scoring_job(
        db_session,
        scorer=scorer,
        thresholds=thresholds,
        publisher=fake_publisher,
        transaction_id="txn_demo_1001",
    )
    second = process_scoring_job(
        db_session,
        scorer=scorer,
        thresholds=thresholds,
        publisher=fake_publisher,
        transaction_id="txn_demo_1001",
    )

    assert first.created_prediction is True
    assert second.created_prediction is False
    assert first.created_case is True
    assert second.created_case is False
    assert second.case is not None
    assert second.case.case_id == first.case.case_id
    assert db_session.query(Prediction).count() == 1
    assert db_session.query(InvestigationCase).count() == 1
    assert float(second.prediction.risk_score) == float(first.prediction.risk_score)


def test_missing_transaction_raises_permanent_error(db_session, scorer, fake_publisher):
    with pytest.raises(PermanentJobError, match="transaction not found"):
        process_scoring_job(
            db_session,
            scorer=scorer,
            thresholds=_thresholds(0.0, 0.0),
            publisher=fake_publisher,
            transaction_id="missing_txn",
        )


def test_case_service_is_idempotent_and_deterministic(db_session):
    _submit(db_session)
    first, created_first = case_service.get_or_create_investigation_case(
        db_session, "txn_demo_1001"
    )
    second, created_second = case_service.get_or_create_investigation_case(
        db_session, "txn_demo_1001"
    )
    assert created_first is True
    assert created_second is False
    assert first.case_id == second.case_id
    assert first.case_id.startswith("case_")


@dataclass
class RecordingDeliveryChannel:
    acked: list[int] = field(default_factory=list)
    nacked: list[tuple[int, bool]] = field(default_factory=list)
    published: list[dict] = field(default_factory=list)
    fail_publish: bool = False

    def basic_ack(self, delivery_tag: int) -> None:
        self.acked.append(delivery_tag)

    def basic_nack(self, delivery_tag: int, requeue: bool = True) -> None:
        self.nacked.append((delivery_tag, requeue))

    def basic_publish(self, **kwargs) -> None:
        if self.fail_publish:
            raise OSError("channel closed")
        self.published.append(kwargs)


class FailingScorer:
    model_name = "FakeModel"
    model_version = "1.0"

    def score_transaction(self, transaction):
        raise ModelScoringError("simulated model failure")


def _run_delivery(
    db_session_factory,
    *,
    scorer,
    publisher,
    body: bytes,
    headers: dict | None = None,
    session_factory=None,
    channel: RecordingDeliveryChannel | None = None,
    topology=None,
):
    channel = channel or RecordingDeliveryChannel()
    method = SimpleNamespace(delivery_tag=7)
    properties = SimpleNamespace(
        headers=headers if headers is not None else {ATTEMPT_HEADER: 1},
        correlation_id="corr-delivery",
        message_id="msg-1",
    )
    handle_scoring_delivery(
        channel,
        method,
        properties,
        body,
        session_factory=session_factory or db_session_factory,
        scorer=scorer,
        thresholds=_thresholds(1.0, 1.0),
        publisher=publisher,
        topology=topology,
    )
    return channel


def test_delivery_acks_after_successful_processing(
    db_session, db_session_factory, scorer, fake_publisher
):
    _submit(db_session)
    body, _ = build_scoring_job("txn_demo_1001").to_amqp()

    channel = _run_delivery(
        db_session_factory,
        scorer=scorer,
        publisher=fake_publisher,
        body=body,
    )

    assert channel.acked == [7]
    assert channel.nacked == []
    assert channel.published == []
    db_session.expire_all()
    assert db_session.query(Prediction).count() == 1


def test_delivery_dead_letters_malformed_message(
    db_session_factory, scorer, fake_publisher
):
    channel = _run_delivery(
        db_session_factory,
        scorer=scorer,
        publisher=fake_publisher,
        body=b"not-json",
    )
    assert channel.acked == []
    assert channel.nacked == [(7, False)]


def test_delivery_dead_letters_missing_transaction_without_retry(
    db_session_factory, scorer, fake_publisher
):
    body, _ = build_scoring_job("missing_txn").to_amqp()
    channel = _run_delivery(
        db_session_factory,
        scorer=scorer,
        publisher=fake_publisher,
        body=body,
    )
    assert channel.acked == []
    assert channel.nacked == [(7, False)]
    assert channel.published == []


def test_retryable_failure_schedules_retry_with_incremented_attempt(
    db_session, db_session_factory, fake_publisher
):
    _submit(db_session)
    body, _ = build_scoring_job("txn_demo_1001").to_amqp()

    channel = _run_delivery(
        db_session_factory,
        scorer=FailingScorer(),
        publisher=fake_publisher,
        body=body,
    )

    assert channel.acked == [7]
    assert channel.nacked == []
    assert len(channel.published) == 1
    sent = channel.published[0]
    assert sent["exchange"] == RETRY_EXCHANGE
    assert sent["routing_key"] == "scoring.retry.1"
    assert sent["body"] == body
    assert sent["properties"].delivery_mode == 2
    assert sent["properties"].headers[ATTEMPT_HEADER] == 2
    assert sent["properties"].correlation_id == "corr-delivery"


def test_last_attempt_dead_letters_instead_of_retrying(
    db_session, db_session_factory, fake_publisher
):
    _submit(db_session)
    body, _ = build_scoring_job("txn_demo_1001").to_amqp()

    channel = _run_delivery(
        db_session_factory,
        scorer=FailingScorer(),
        publisher=fake_publisher,
        body=body,
        headers={ATTEMPT_HEADER: 3},
    )

    assert channel.acked == []
    assert channel.nacked == [(7, False)]
    assert channel.published == []


def test_retry_publish_failure_dead_letters(
    db_session, db_session_factory, fake_publisher
):
    _submit(db_session)
    body, _ = build_scoring_job("txn_demo_1001").to_amqp()
    channel = RecordingDeliveryChannel(fail_publish=True)

    _run_delivery(
        db_session_factory,
        scorer=FailingScorer(),
        publisher=fake_publisher,
        body=body,
        channel=channel,
    )

    assert channel.acked == []
    assert channel.nacked == [(7, False)]
