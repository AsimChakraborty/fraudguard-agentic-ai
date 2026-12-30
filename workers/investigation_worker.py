"""Asynchronous investigation worker (FR-04, FR-05, spec §13).

Processing contract:
- Consume an `investigate_case` job, run the LangGraph investigation flow,
  persist the structured report before acknowledging, and move the case from
  `pending_investigation` -> `investigating` -> `pending_human_review`.
- Failed runs mark the case `error` with an audit event; transient failures use
  bounded retries with backoff and then dead-letter.
- Duplicate delivery is idempotent: cases already in review or with a stored
  report are acknowledged without creating a second report.
"""

from __future__ import annotations

import signal
import threading
import time
from dataclasses import dataclass
from typing import Any

import pika
from pika import BasicProperties
from sqlalchemy.orm import Session, sessionmaker

from agents.errors import PermanentInvestigationError
from agents.graph import run_investigation_graph
from agents.llm import GroqLLMClient, LLMClient
from agents.tools.policies import PolicyRetriever
from app.core import metrics
from app.core.config import get_settings
from app.core.enums import CaseStatus
from app.core.logging import configure_logging, get_logger
from app.db.session import get_session_factory
from app.messaging.messages import (
    JOB_TYPE_INVESTIGATE_CASE,
    InvalidMessageError,
    JobMessage,
    parse_job_message,
)
from app.messaging.queues import (
    ATTEMPT_HEADER,
    JOB_INVESTIGATION,
    RETRY_EXCHANGE,
    QueueTopology,
    RetryPolicy,
    declare_topology,
    retry_routing_key,
    work_queue,
)
from app.services import agent_state_service, audit_service, case_service
from rag.retrieval import QdrantPolicyRetriever

logger = get_logger("workers.investigation")


class PermanentJobError(PermanentInvestigationError):
    """Raised when retrying an investigation job cannot succeed."""


@dataclass(frozen=True, slots=True)
class InvestigationResult:
    """Outcome of processing one investigation job."""

    case_id: str
    transaction_id: str
    agent_run_id: str | None
    status: CaseStatus
    report: dict[str, Any] | None
    created_report: bool
    skipped: bool


def _skipped_result(db: Session, case: Any) -> InvestigationResult:
    report = case_service.get_latest_report(db, case.case_id)
    return InvestigationResult(
        case_id=case.case_id,
        transaction_id=case.transaction_id,
        agent_run_id=report.agent_run_id if report is not None else None,
        status=case.status,
        report=report.report_json if report is not None else None,
        created_report=False,
        skipped=True,
    )


def _mark_case_error(
    db: Session,
    case_id: str,
    *,
    error_type: str,
    correlation_id: str | None,
) -> None:
    """Record an `error` status and audit event for a failed investigation run."""
    try:
        db.rollback()
        case = case_service.get_case(db, case_id)
        if case is None or case.status in case_service.FINAL_REVIEW_STATUSES:
            return
        state = agent_state_service.get_state(db, case_id)
        case_service.set_case_status(db, case, CaseStatus.ERROR, commit=True)
        audit_service.record_audit_event(
            db,
            event_type="investigation_failed",
            actor_type="agent",
            actor_id=state.agent_run_id if state is not None else None,
            case_id=case.case_id,
            transaction_id=case.transaction_id,
            event_metadata={
                "error_type": error_type,
                "correlation_id": correlation_id,
            },
            commit=True,
        )
    except Exception as audit_exc:
        db.rollback()
        logger.error(
            "failed to record investigation error",
            extra={
                "case_id": case_id,
                "error": type(audit_exc).__name__,
            },
        )


def process_investigation_job(
    db: Session,
    *,
    case_id: str,
    llm: LLMClient,
    policy_retriever: PolicyRetriever | None = None,
    correlation_id: str | None = None,
    max_steps: int = 12,
    timeout_seconds: float = 60.0,
    tool_timeout_seconds: float = 5.0,
    history_limit: int = 25,
) -> InvestigationResult:
    """Run or resume the investigation graph for one case idempotently."""
    case = case_service.get_case(db, case_id)
    if case is None:
        raise PermanentJobError(f"case not found: {case_id}")

    if case.status in case_service.FINAL_REVIEW_STATUSES:
        return _skipped_result(db, case)
    if case.status is CaseStatus.PENDING_HUMAN_REVIEW:
        existing_report = case_service.get_latest_report(db, case_id)
        if existing_report is not None:
            return _skipped_result(db, case)

    transaction_id = case.transaction_id
    case_service.set_case_status(db, case, CaseStatus.INVESTIGATING, commit=True)
    existing_state = agent_state_service.get_state(db, case_id)
    actor_id = (
        existing_state.agent_run_id
        if existing_state is not None and existing_state.state_status == "in_progress"
        else None
    )
    audit_service.record_audit_event(
        db,
        event_type="investigation_started",
        actor_type="agent",
        actor_id=actor_id,
        case_id=case_id,
        transaction_id=transaction_id,
        event_metadata={"correlation_id": correlation_id},
        commit=True,
    )

    started = time.perf_counter()
    try:
        state = run_investigation_graph(
            db,
            case_id=case_id,
            llm=llm,
            policy_retriever=policy_retriever,
            max_steps=max_steps,
            timeout_seconds=timeout_seconds,
            tool_timeout_seconds=tool_timeout_seconds,
            history_limit=history_limit,
        )
    except Exception as exc:
        metrics.observe_agent_run("failed", time.perf_counter() - started)
        _mark_case_error(
            db,
            case_id,
            error_type=type(exc).__name__,
            correlation_id=correlation_id,
        )
        raise
    metrics.observe_agent_run("completed", time.perf_counter() - started)

    refreshed_case = case_service.get_case(db, case_id)
    if refreshed_case is None:
        raise PermanentJobError(f"case disappeared after investigation: {case_id}")
    persisted = state.get("persisted") or {}
    report = state.get("report")
    return InvestigationResult(
        case_id=case_id,
        transaction_id=transaction_id,
        agent_run_id=state.get("agent_run_id"),
        status=refreshed_case.status,
        report=dict(report) if isinstance(report, dict) else None,
        created_report=bool(persisted.get("created", False)),
        skipped=False,
    )


def _retryable(exc: Exception) -> bool:
    return not isinstance(exc, (PermanentJobError, InvalidMessageError, ValueError))


class InvestigationWorker:
    """RabbitMQ consumer that processes investigation jobs."""

    def __init__(
        self,
        *,
        rabbitmq_url: str,
        session_factory: sessionmaker[Session],
        llm: LLMClient,
        policy_retriever: PolicyRetriever | None = None,
        topology: QueueTopology | None = None,
        max_steps: int = 12,
        timeout_seconds: float = 60.0,
        tool_timeout_seconds: float = 5.0,
        history_limit: int = 25,
    ) -> None:
        self._rabbitmq_url = rabbitmq_url
        self._session_factory = session_factory
        self._llm = llm
        self._policy_retriever = policy_retriever
        self._topology = topology or QueueTopology()
        self._max_steps = max_steps
        self._timeout_seconds = timeout_seconds
        self._tool_timeout_seconds = tool_timeout_seconds
        self._history_limit = history_limit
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
        handle_investigation_delivery(
            channel,
            method,
            properties,
            body,
            session_factory=self._session_factory,
            llm=self._llm,
            policy_retriever=self._policy_retriever,
            topology=self._topology,
            max_steps=self._max_steps,
            timeout_seconds=self._timeout_seconds,
            tool_timeout_seconds=self._tool_timeout_seconds,
            history_limit=self._history_limit,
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
                queue=work_queue(JOB_INVESTIGATION),
                on_message_callback=self._on_message,
                auto_ack=False,
            )
            logger.info(
                "investigation worker consuming",
                extra={"queue": work_queue(JOB_INVESTIGATION)},
            )
            while not self._stopping.is_set():
                connection.process_data_events(time_limit=0.5)
        finally:
            try:
                if self._consumer_tag is not None and channel.is_open:
                    channel.cancel(self._consumer_tag)
            except Exception:
                logger.warning("error cancelling investigation consumer")
            try:
                if connection.is_open:
                    connection.close()
            except Exception:
                logger.warning("error closing investigation worker connection")
            if in_main_thread:
                for sig, handler in previous_handlers.items():
                    signal.signal(sig, handler)
            logger.info("investigation worker stopped")


def _dead_letter(channel: Any, delivery_tag: int, reason: str) -> None:
    logger.warning("dead-lettering investigation job", extra={"reason": reason})
    metrics.observe_dlq("investigation")
    metrics.observe_worker_outcome("investigation", "dead_lettered")
    channel.basic_nack(delivery_tag=delivery_tag, requeue=False)


def _audit_retry_scheduled(
    session_factory: sessionmaker[Session],
    *,
    case_id: str,
    error_type: str,
    attempt: int,
    next_attempt: int,
    correlation_id: str | None,
) -> None:
    """Record a retry-scheduled audit event in its own session."""
    audit_db = session_factory()
    try:
        case = case_service.get_case(audit_db, case_id)
        audit_service.record_audit_event(
            audit_db,
            event_type="investigation_retry_scheduled",
            actor_type="agent",
            actor_id="investigation_worker",
            case_id=case.case_id if case is not None else None,
            transaction_id=case.transaction_id if case is not None else None,
            event_metadata={
                "case_id": case_id,
                "error_type": error_type,
                "attempt": attempt,
                "next_attempt": next_attempt,
                "correlation_id": correlation_id,
            },
            commit=True,
        )
    except Exception as audit_exc:
        audit_db.rollback()
        logger.warning(
            "failed to record investigation retry audit event",
            extra={"error": type(audit_exc).__name__},
        )
    finally:
        audit_db.close()


def handle_investigation_delivery(
    channel: Any,
    method: Any,
    properties: Any,
    body: bytes,
    *,
    session_factory: sessionmaker[Session],
    llm: LLMClient,
    policy_retriever: PolicyRetriever | None = None,
    topology: QueueTopology | None = None,
    max_steps: int = 12,
    timeout_seconds: float = 60.0,
    tool_timeout_seconds: float = 5.0,
    history_limit: int = 25,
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

    if job.job_type != JOB_TYPE_INVESTIGATE_CASE:
        _dead_letter(channel, method.delivery_tag, f"unexpected job_type: {job.job_type}")
        return

    db = session_factory()
    try:
        result = process_investigation_job(
            db,
            case_id=job.payload["case_id"],
            llm=llm,
            policy_retriever=policy_retriever,
            correlation_id=job.correlation_id,
            max_steps=max_steps,
            timeout_seconds=timeout_seconds,
            tool_timeout_seconds=tool_timeout_seconds,
            history_limit=history_limit,
        )
    except Exception as exc:
        db.rollback()
        if not _retryable(exc):
            logger.error(
                "permanent investigation job failure",
                extra={
                    "case_id": job.payload.get("case_id"),
                    "correlation_id": job.correlation_id,
                    "error": type(exc).__name__,
                },
            )
            _dead_letter(
                channel,
                method.delivery_tag,
                f"permanent failure: {type(exc).__name__}",
            )
            return

        next_attempt = job.attempt + 1
        if next_attempt > resolved_topology.policy.max_attempts:
            logger.error(
                "investigation job exhausted retries",
                extra={
                    "case_id": job.payload.get("case_id"),
                    "correlation_id": job.correlation_id,
                    "attempts": job.attempt,
                    "error": type(exc).__name__,
                },
            )
            _dead_letter(channel, method.delivery_tag, "retries exhausted")
            return

        retry_headers = {**headers, ATTEMPT_HEADER: next_attempt}
        try:
            channel.basic_publish(
                exchange=RETRY_EXCHANGE,
                routing_key=retry_routing_key(JOB_INVESTIGATION, job.attempt),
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
                "failed to enqueue investigation retry; dead-lettering",
                extra={
                    "case_id": job.payload.get("case_id"),
                    "correlation_id": job.correlation_id,
                    "error": type(publish_exc).__name__,
                },
            )
            _dead_letter(channel, method.delivery_tag, "retry enqueue failed")
            return

        _audit_retry_scheduled(
            session_factory,
            case_id=job.payload["case_id"],
            error_type=type(exc).__name__,
            attempt=job.attempt,
            next_attempt=next_attempt,
            correlation_id=job.correlation_id,
        )
        metrics.observe_retry("investigation")
        metrics.observe_worker_outcome("investigation", "retry_scheduled")
        logger.info(
            "investigation job scheduled for retry",
            extra={
                "case_id": job.payload.get("case_id"),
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

    metrics.observe_worker_outcome("investigation", "processed")
    logger.info(
        "investigation job processed",
        extra={
            "case_id": result.case_id,
            "correlation_id": job.correlation_id,
            "agent_run_id": result.agent_run_id,
            "status": result.status.value,
            "created_report": result.created_report,
            "skipped": result.skipped,
        },
    )
    channel.basic_ack(delivery_tag=method.delivery_tag)


def main() -> None:
    """CLI entry point: run the investigation worker from application settings."""
    settings = get_settings()
    configure_logging(
        settings.log_level,
        log_dir=settings.log_dir_full_path,
        log_filename="investigation_worker.log",
        log_to_file=settings.log_to_file,
        max_bytes=settings.log_max_bytes,
        backup_count=settings.log_backup_count,
    )
    if not settings.groq_api_key:
        logger.warning("GROQ_API_KEY is not configured; investigation runs will fail")
    policy_retriever: PolicyRetriever | None
    try:
        policy_retriever = QdrantPolicyRetriever.from_settings(settings)
    except Exception as exc:
        logger.warning(
            "policy retriever unavailable; policy search will report missing evidence",
            extra={"error": type(exc).__name__},
        )
        policy_retriever = None
    worker = InvestigationWorker(
        rabbitmq_url=settings.rabbitmq_url,
        session_factory=get_session_factory(settings),
        llm=GroqLLMClient.from_settings(settings),
        policy_retriever=policy_retriever,
        topology=QueueTopology(
            policy=RetryPolicy(
                max_attempts=settings.max_delivery_attempts,
                base_delay_ms=settings.retry_backoff_ms,
            )
        ),
        max_steps=settings.agent_max_steps,
        timeout_seconds=settings.agent_timeout_seconds,
        tool_timeout_seconds=settings.agent_tool_timeout_seconds,
        history_limit=settings.agent_history_limit,
    )
    worker.run()


if __name__ == "__main__":
    main()
