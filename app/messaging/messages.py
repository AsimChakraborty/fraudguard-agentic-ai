"""Job message envelope used on RabbitMQ queues."""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from pika import BasicProperties

from app.messaging.queues import (
    ATTEMPT_HEADER,
    JOB_INVESTIGATION,
    JOB_SCORING,
    routing_key_for,
)

JOB_TYPE_SCORE_TRANSACTION = "score_transaction"
JOB_TYPE_INVESTIGATE_CASE = "investigate_case"

_JOB_TYPE_TO_KIND = {
    JOB_TYPE_SCORE_TRANSACTION: JOB_SCORING,
    JOB_TYPE_INVESTIGATE_CASE: JOB_INVESTIGATION,
}


class InvalidMessageError(ValueError):
    """Raised when a queue message is malformed or of an unknown type."""


@dataclass(frozen=True, slots=True)
class JobMessage:
    """Typed job envelope carried in a persistent AMQP message."""

    job_type: str
    payload: dict[str, str]
    message_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    correlation_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    attempt: int = 1

    @property
    def job_kind(self) -> str:
        return _JOB_TYPE_TO_KIND[self.job_type]

    @property
    def routing_key(self) -> str:
        return routing_key_for(self.job_kind)

    def to_body(self) -> bytes:
        """Serialize the envelope to JSON bytes."""
        return json.dumps(
            {"job_type": self.job_type, "payload": self.payload},
            separators=(",", ":"),
        ).encode("utf-8")

    def to_amqp(self) -> tuple[bytes, BasicProperties]:
        """Return `(body, properties)` for a persistent, correlated AMQP message."""
        properties = BasicProperties(
            delivery_mode=2,
            content_type="application/json",
            message_id=self.message_id,
            correlation_id=self.correlation_id,
            headers={ATTEMPT_HEADER: self.attempt},
        )
        return self.to_body(), properties


def build_scoring_job(transaction_id: str, correlation_id: str | None = None) -> JobMessage:
    """Build a scoring job for `transaction_id`."""
    if not transaction_id:
        raise ValueError("transaction_id must not be empty")
    return JobMessage(
        job_type=JOB_TYPE_SCORE_TRANSACTION,
        payload={"transaction_id": transaction_id},
        correlation_id=correlation_id or str(uuid.uuid4()),
    )


def build_investigation_job(case_id: str, correlation_id: str | None = None) -> JobMessage:
    """Build an investigation job for `case_id`."""
    if not case_id:
        raise ValueError("case_id must not be empty")
    return JobMessage(
        job_type=JOB_TYPE_INVESTIGATE_CASE,
        payload={"case_id": case_id},
        correlation_id=correlation_id or str(uuid.uuid4()),
    )


def _parse_attempt(headers: Mapping[str, Any] | None) -> int:
    if not headers:
        return 1
    raw = headers.get(ATTEMPT_HEADER, 1)
    try:
        attempt = int(raw)
    except (TypeError, ValueError) as exc:
        raise InvalidMessageError(f"invalid {ATTEMPT_HEADER} header: {raw!r}") from exc
    if attempt < 1:
        raise InvalidMessageError(f"{ATTEMPT_HEADER} must be >= 1")
    return attempt


def parse_job_message(
    body: bytes | str,
    *,
    headers: Mapping[str, Any] | None = None,
    correlation_id: str | None = None,
    message_id: str | None = None,
) -> JobMessage:
    """Parse and validate an AMQP message body + headers into a `JobMessage`."""
    try:
        raw = json.loads(body.decode("utf-8") if isinstance(body, bytes) else body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InvalidMessageError("message body is not valid JSON") from exc
    if not isinstance(raw, dict):
        raise InvalidMessageError("message body must be a JSON object")

    job_type = raw.get("job_type")
    payload = raw.get("payload")
    if job_type not in _JOB_TYPE_TO_KIND:
        raise InvalidMessageError(f"unknown job_type: {job_type!r}")
    if not isinstance(payload, dict):
        raise InvalidMessageError("payload must be an object")

    required_key = (
        "transaction_id" if job_type == JOB_TYPE_SCORE_TRANSACTION else "case_id"
    )
    value = payload.get(required_key)
    if not isinstance(value, str) or not value:
        raise InvalidMessageError(f"payload.{required_key} must be a non-empty string")

    return JobMessage(
        job_type=job_type,
        payload={required_key: value},
        message_id=message_id or str(uuid.uuid4()),
        correlation_id=correlation_id or str(uuid.uuid4()),
        attempt=_parse_attempt(headers),
    )
