"""Asynchronous fraud-scoring worker (FR-02, FR-03, spec §13).

Processing contract:
- Consume a scoring job, score the transaction with the versioned model, and
  persist the prediction before acknowledging.
- Route the score through the versioned thresholds. Investigation-band scores
  idempotently create a case and publish an investigation job.
- Permanent errors dead-letter immediately; transient errors are retried with
  exponential backoff using the retry queues, then dead-lettered.
"""

from __future__ import annotations

import signal
import threading
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import pika
from pika import BasicProperties
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core import metrics
from app.core.config import get_settings
from app.core.enums import CaseStatus, PredictionStatus
from app.core.logging import configure_logging, get_logger
from app.core.thresholds import RiskBand, ThresholdConfig, load_thresholds, route_score
from app.db.models import InvestigationCase, Prediction
from app.db.session import get_session_factory
from app.messaging.messages import (
    InvalidMessageError,
    JobMessage,
    parse_job_message,
)
from app.messaging.publisher import PublisherProtocol, RabbitPublisher
from app.messaging.queues import (
    ATTEMPT_HEADER,
    JOB_SCORING,
    RETRY_EXCHANGE,
    QueueTopology,
    RetryPolicy,
    declare_topology,
    retry_routing_key,
    work_queue,
)
from app.services import audit_service, case_service, transaction_service
from app.services.feature_adapter import FeatureAdapterError
from app.services.model_loader import FraudScorer

logger = get_logger("workers.scoring")


class PermanentJobError(Exception):
    """Raised when retrying a job cannot succeed (e.g. invalid or missing data)."""


@dataclass(frozen=True, slots=True)
class ScoringResult:
    """Outcome of processing one scoring job."""

    transaction_id: str
    prediction: Prediction
    risk_band: RiskBand
    case: InvestigationCase | None
    created_prediction: bool
    created_case: bool
    published_investigation: bool


def _prediction_for_model(
    db: Session, transaction_id: str, scorer: FraudScorer
) -> Prediction | None:
    return transaction_service.get_prediction_for_model(
        db, transaction_id, scorer.model_name, scorer.model_version
    )


def process_scoring_job(
    db: Session,
    *,
    scorer: FraudScorer,
    thresholds: ThresholdConfig,
    publisher: PublisherProtocol,
    transaction_id: str,
    correlation_id: str | None = None,
) -> ScoringResult:
    """Score one transaction, persist the prediction, and route by risk band.

    Idempotent: a prediction that already exists for the same transaction and
    model version is reused instead of re-scored, and the investigation case
    lookup/creation is safe under duplicate delivery.
    """
    transaction = transaction_service.get_transaction(db, transaction_id)
    if transaction is None:
        raise PermanentJobError(f"transaction not found: {transaction_id}")

    prediction = _prediction_for_model(db, transaction_id, scorer)
    created_prediction = False
    if prediction is None:
        try:
            score = scorer.score_transaction(transaction)
        except FeatureAdapterError as exc:
            raise PermanentJobError(f"invalid transaction features: {exc}") from exc

        prediction = Prediction(
            transaction_id=transaction_id,
            model_name=scorer.model_name,
            model_version=scorer.model_version,
            risk_score=Decimal(f"{score.risk_score:.5f}"),
            threshold_version=thresholds.version,
            prediction_status=PredictionStatus.SCORED,
            scored_at=score.scored_at,
        )
        db.add(prediction)
        try:
            db.commit()
            db.refresh(prediction)
            created_prediction = True
        except IntegrityError:
            # Another consumer stored the same prediction first; reuse it.
            db.rollback()
            prediction = _prediction_for_model(db, transaction_id, scorer)
            if prediction is None:
                raise

    risk_band = route_score(thresholds, float(prediction.risk_score))
    if created_prediction:
        metrics.observe_prediction(risk_band.value)
    case: InvestigationCase | None = None
    created_case = False
    published_investigation = False

    if risk_band is RiskBand.INVESTIGATION:
        case, created_case = case_service.get_or_create_investigation_case(db, transaction_id)
        if created_case or case.status is CaseStatus.PENDING_INVESTIGATION:
            publisher.publish_investigation_job(case.case_id, correlation_id=correlation_id)
            published_investigation = True

    if created_prediction:
        audit_service.record_audit_event(
            db,
            event_type="prediction_scored",
            actor_type="system",
            actor_id="scoring_worker",
            case_id=case.case_id if case is not None else None,
            transaction_id=transaction_id,
            event_metadata={
                "model_name": scorer.model_name,
                "model_version": scorer.model_version,
                "risk_score": float(prediction.risk_score),
                "threshold_version": thresholds.version,
                "risk_band": risk_band.value,
                "correlation_id": correlation_id,
            },
            commit=True,
        )
    if created_case and case is not None:
        audit_service.record_audit_event(
            db,
            event_type="case_created",
            actor_type="system",
            actor_id="scoring_worker",
            case_id=case.case_id,
            transaction_id=transaction_id,
            event_metadata={
                "risk_band": risk_band.value,
                "risk_score": float(prediction.risk_score),
                "correlation_id": correlation_id,
            },
            commit=True,
        )

    return ScoringResult(
        transaction_id=transaction_id,
        prediction=prediction,
        risk_band=risk_band,
        case=case,
        created_prediction=created_prediction,
        created_case=created_case,
        published_investigation=published_investigation,
    )


def _retryable(exc: Exception) -> bool:
    """Classify exceptions: permanent data errors vs retryable processing failures."""
    return not isinstance(exc, (PermanentJobError, InvalidMessageError, ValueError))


class ScoringWorker:
    """RabbitMQ consumer that processes scoring jobs."""

    def __init__(
        self,
        *,
        rabbitmq_url: str,
        session_factory: sessionmaker[Session],
        scorer: FraudScorer,
        thresholds: ThresholdConfig,
        publisher: PublisherProtocol,
        topology: QueueTopology | None = None,
    ) -> None:
        self._rabbitmq_url = rabbitmq_url
        self._session_factory = session_factory
        self._scorer = scorer
        self._thresholds = thresholds
        self._publisher = publisher
        self._topology = topology or QueueTopology()
        self._stopping = threading.Event()
        self._consumer_tag: str | None = None

    @property
    def topology(self) -> QueueTopology:
        return self._topology

    def request_stop(self, *args: object) -> None:
        """Request a graceful shutdown after the in-flight message finishes."""
        self._stopping.set()

    def _on_message(
        self,
        channel: Any,
        method: Any,
        properties: Any,
        body: bytes,
    ) -> None:
        handle_scoring_delivery(
            channel,
            method,
            properties,
            body,
            session_factory=self._session_factory,
            scorer=self._scorer,
            thresholds=self._thresholds,
            publisher=self._publisher,
            topology=self._topology,
        )

    def run(self) -> None:
        """Connect, declare topology, and consume until a stop is requested."""
        parameters = pika.URLParameters(self._rabbitmq_url)
        parameters.socket_timeout = 5
        parameters.heartbeat = 30
        connection = pika.BlockingConnection(parameters)
        channel = connection.channel()
        channel.confirm_delivery()
        declare_topology(channel, self._topology)
        channel.basic_qos(prefetch_count=1)

        in_main_thread = threading.current_thread() is threading.main_thread()
        previous_handlers: dict[int, Any] = {}
        if in_main_thread:
            for sig in (signal.SIGINT, signal.SIGTERM):
                previous_handlers[sig] = signal.getsignal(sig)
                signal.signal(sig, self.request_stop)

        try:
            self._consumer_tag = channel.basic_consume(
                queue=work_queue(JOB_SCORING),
                on_message_callback=self._on_message,
                auto_ack=False,
            )
            logger.info("scoring worker consuming", extra={"queue": work_queue(JOB_SCORING)})
            while not self._stopping.is_set():
                connection.process_data_events(time_limit=0.5)
        finally:
            try:
                if self._consumer_tag is not None and channel.is_open:
                    channel.cancel(self._consumer_tag)
            except Exception:
                logger.warning("error cancelling scoring consumer")
            try:
                if connection.is_open:
                    connection.close()
            except Exception:
                logger.warning("error closing scoring worker connection")
            if in_main_thread:
                for sig, handler in previous_handlers.items():
                    signal.signal(sig, handler)
            logger.info("scoring worker stopped")


def _dead_letter(channel: Any, delivery_tag: int, reason: str) -> None:
    logger.warning("dead-lettering scoring job", extra={"reason": reason})
    metrics.observe_dlq("scoring")
    metrics.observe_worker_outcome("scoring", "dead_lettered")
    channel.basic_nack(delivery_tag=delivery_tag, requeue=False)


def _audit_scoring_failure(
    db: Session,
    *,
    transaction_id: str | None,
    error_type: str,
    attempt: int,
    disposition: str,
) -> None:
    """Record a scoring failure/retry/DLQ event without masking the original error."""
    try:
        db.rollback()
        exists = (
            transaction_id is not None
            and transaction_service.get_transaction(db, transaction_id) is not None
        )
        audit_service.record_audit_event(
            db,
            event_type="scoring_failed",
            actor_type="system",
            actor_id="scoring_worker",
            transaction_id=transaction_id if exists else None,
            event_metadata={
                "transaction_id": transaction_id,
                "error_type": error_type,
                "attempt": attempt,
                "disposition": disposition,
            },
            commit=True,
        )
    except Exception as audit_exc:
        db.rollback()
        logger.warning(
            "failed to record scoring failure audit event",
            extra={"error": type(audit_exc).__name__},
        )


def handle_scoring_delivery(
    channel: Any,
    method: Any,
    properties: Any,
    body: bytes,
    *,
    session_factory: sessionmaker[Session],
    scorer: FraudScorer,
    thresholds: ThresholdConfig,
    publisher: PublisherProtocol,
    topology: QueueTopology | None = None,
) -> None:
    """Handle one AMQP delivery: process, ack, retry with backoff, or dead-letter."""
    resolved_topology = topology or QueueTopology()
    headers = getattr(properties, "headers", None) or {}
    correlation_id = getattr(properties, "correlation_id", None)
    message_id = getattr(properties, "message_id", None)

    try:
        job: JobMessage = parse_job_message(
            body,
            headers=headers,
            correlation_id=correlation_id,
            message_id=message_id,
        )
    except InvalidMessageError as exc:
        _dead_letter(channel, method.delivery_tag, f"invalid message: {exc}")
        return

    db = session_factory()
    try:
        result = process_scoring_job(
            db,
            scorer=scorer,
            thresholds=thresholds,
            publisher=publisher,
            transaction_id=job.payload["transaction_id"],
            correlation_id=job.correlation_id,
        )
    except Exception as exc:
        db.rollback()
        if not _retryable(exc):
            logger.error(
                "permanent scoring job failure",
                extra={
                    "transaction_id": job.payload.get("transaction_id"),
                    "correlation_id": job.correlation_id,
                    "error": type(exc).__name__,
                },
            )
            _audit_scoring_failure(
                db,
                transaction_id=job.payload.get("transaction_id"),
                error_type=type(exc).__name__,
                attempt=job.attempt,
                disposition="dead_lettered",
            )
            _dead_letter(channel, method.delivery_tag, f"permanent failure: {type(exc).__name__}")
            return

        next_attempt = job.attempt + 1
        if next_attempt > resolved_topology.policy.max_attempts:
            logger.error(
                "scoring job exhausted retries",
                extra={
                    "transaction_id": job.payload.get("transaction_id"),
                    "correlation_id": job.correlation_id,
                    "attempts": job.attempt,
                    "error": type(exc).__name__,
                },
            )
            _audit_scoring_failure(
                db,
                transaction_id=job.payload.get("transaction_id"),
                error_type=type(exc).__name__,
                attempt=job.attempt,
                disposition="dead_lettered",
            )
            _dead_letter(channel, method.delivery_tag, "retries exhausted")
            return

        retry_headers = {**headers, ATTEMPT_HEADER: next_attempt}
        try:
            channel.basic_publish(
                exchange=RETRY_EXCHANGE,
                routing_key=retry_routing_key(JOB_SCORING, job.attempt),
                body=body,
                properties=BasicProperties(
                    delivery_mode=2,
                    content_type="application/json",
                    message_id=job.message_id,
                    correlation_id=job.correlation_id,
                    headers=retry_headers,
                ),
            )
        except Exception as publish_exc:
            logger.error(
                "failed to enqueue scoring retry; dead-lettering",
                extra={
                    "transaction_id": job.payload.get("transaction_id"),
                    "correlation_id": job.correlation_id,
                    "error": type(publish_exc).__name__,
                },
            )
            _audit_scoring_failure(
                db,
                transaction_id=job.payload.get("transaction_id"),
                error_type=type(exc).__name__,
                attempt=job.attempt,
                disposition="retry_enqueue_failed",
            )
            _dead_letter(channel, method.delivery_tag, "retry enqueue failed")
            return

        _audit_scoring_failure(
            db,
            transaction_id=job.payload.get("transaction_id"),
            error_type=type(exc).__name__,
            attempt=job.attempt,
            disposition="retry_scheduled",
        )
        metrics.observe_retry("scoring")
        metrics.observe_worker_outcome("scoring", "retry_scheduled")
        logger.info(
            "scoring job scheduled for retry",
            extra={
                "transaction_id": job.payload.get("transaction_id"),
                "correlation_id": job.correlation_id,
                "next_attempt": next_attempt,
                "delay_ms": resolved_topology.policy.delay_ms(job.attempt),
                "error": type(exc).__name__,
            },
        )
        channel.basic_ack(delivery_tag=method.delivery_tag)
        return
    finally:
        db.close()

    metrics.observe_worker_outcome("scoring", "processed")
    logger.info(
        "scoring job processed",
        extra={
            "transaction_id": result.transaction_id,
            "correlation_id": job.correlation_id,
            "risk_band": result.risk_band.value,
            "created_prediction": result.created_prediction,
            "created_case": result.created_case,
        },
    )
    channel.basic_ack(delivery_tag=method.delivery_tag)


def main() -> None:
    """CLI entry point: run the scoring worker from application settings."""
    settings = get_settings()
    configure_logging(
        settings.log_level,
        log_dir=settings.log_dir_full_path,
        log_filename="scoring_worker.log",
        log_to_file=settings.log_to_file,
        max_bytes=settings.log_max_bytes,
        backup_count=settings.log_backup_count,
    )
    worker = ScoringWorker(
        rabbitmq_url=settings.rabbitmq_url,
        session_factory=get_session_factory(settings),
        scorer=FraudScorer.from_settings(settings),
        thresholds=load_thresholds(settings.threshold_version),
        publisher=RabbitPublisher(settings),
        topology=QueueTopology(
            policy=RetryPolicy(
                max_attempts=settings.max_delivery_attempts,
                base_delay_ms=settings.retry_backoff_ms,
            )
        ),
    )
    worker.run()


if __name__ == "__main__":
    main()
