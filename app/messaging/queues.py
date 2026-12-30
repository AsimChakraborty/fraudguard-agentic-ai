"""RabbitMQ topology definitions, retry policy, and queue naming (spec §13).

Topology:
- Direct exchange `fraudguard.jobs` routes work to `fraudguard.scoring` and
  `fraudguard.investigation`.
- Each work queue dead-letters to `fraudguard.dlx` -> `fraudguard.<job>.dlq`.
- Retry queues `fraudguard.<job>.retry.<attempt>` hold failed messages for an
  exponential backoff, then dead-letter back to the work queue. The message
  header `x-attempt` tracks the number of processing attempts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

MAIN_EXCHANGE = "fraudguard.jobs"
DLX_EXCHANGE = "fraudguard.dlx"
RETRY_EXCHANGE = "fraudguard.retry"

JOB_SCORING = "scoring"
JOB_INVESTIGATION = "investigation"

SCORING_ROUTING_KEY = "scoring"
INVESTIGATION_ROUTING_KEY = "investigation"

ATTEMPT_HEADER = "x-attempt"


class _ChannelLike(Protocol):
    def exchange_declare(self, **kwargs: Any) -> Any: ...

    def queue_declare(self, **kwargs: Any) -> Any: ...

    def queue_bind(self, **kwargs: Any) -> Any: ...


def work_queue(job: str) -> str:
    return f"fraudguard.{job}"


def dlq(job: str) -> str:
    return f"fraudguard.{job}.dlq"


def retry_queue(job: str, attempt: int) -> str:
    return f"fraudguard.{job}.retry.{attempt}"


def retry_routing_key(job: str, attempt: int) -> str:
    return f"{job}.retry.{attempt}"


def routing_key_for(job: str) -> str:
    if job == JOB_SCORING:
        return SCORING_ROUTING_KEY
    if job == JOB_INVESTIGATION:
        return INVESTIGATION_ROUTING_KEY
    raise ValueError(f"unknown job type: {job}")


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Bounded retry policy with exponential backoff."""

    max_attempts: int = 3
    base_delay_ms: int = 1_000

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if self.base_delay_ms < 0:
            raise ValueError("base_delay_ms must not be negative")

    def delay_ms(self, attempt: int) -> int:
        """Backoff delay before processing retry number `attempt` (1-based)."""
        if attempt < 1:
            raise ValueError("attempt must be at least 1")
        return self.base_delay_ms * (2 ** (attempt - 1))


@dataclass(frozen=True, slots=True)
class QueueTopology:
    """Queue names and retry policy shared by publishers, workers, and tests."""

    policy: RetryPolicy = field(default_factory=RetryPolicy)
    jobs: tuple[str, ...] = (JOB_SCORING, JOB_INVESTIGATION)


def declare_topology(channel: _ChannelLike, topology: QueueTopology | None = None) -> None:
    """Idempotently declare exchanges, work queues, DLQs, and retry queues."""
    resolved = topology or QueueTopology()
    channel.exchange_declare(exchange=MAIN_EXCHANGE, exchange_type="direct", durable=True)
    channel.exchange_declare(exchange=DLX_EXCHANGE, exchange_type="direct", durable=True)
    channel.exchange_declare(exchange=RETRY_EXCHANGE, exchange_type="direct", durable=True)

    for job in resolved.jobs:
        key = routing_key_for(job)
        channel.queue_declare(
            queue=work_queue(job),
            durable=True,
            arguments={
                "x-dead-letter-exchange": DLX_EXCHANGE,
                "x-dead-letter-routing-key": key,
            },
        )
        channel.queue_bind(queue=work_queue(job), exchange=MAIN_EXCHANGE, routing_key=key)

        channel.queue_declare(queue=dlq(job), durable=True)
        channel.queue_bind(queue=dlq(job), exchange=DLX_EXCHANGE, routing_key=key)

        for attempt in range(1, resolved.policy.max_attempts):
            channel.queue_declare(
                queue=retry_queue(job, attempt),
                durable=True,
                arguments={
                    "x-message-ttl": resolved.policy.delay_ms(attempt),
                    "x-dead-letter-exchange": MAIN_EXCHANGE,
                    "x-dead-letter-routing-key": key,
                },
            )
            channel.queue_bind(
                queue=retry_queue(job, attempt),
                exchange=RETRY_EXCHANGE,
                routing_key=retry_routing_key(job, attempt),
            )
