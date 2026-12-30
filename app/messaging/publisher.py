"""Publisher with confirms for FraudGuard job queues."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any, Protocol

import pika

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.messaging.messages import (
    JobMessage,
    build_investigation_job,
    build_scoring_job,
)
from app.messaging.queues import MAIN_EXCHANGE, QueueTopology, declare_topology

logger = get_logger(__name__)


class PublisherError(RuntimeError):
    """Raised when a job could not be published to RabbitMQ."""


class PublisherProtocol(Protocol):
    """Minimal publish interface used by API routes and workers."""

    def publish_scoring_job(
        self, transaction_id: str, correlation_id: str | None = None
    ) -> None: ...

    def publish_investigation_job(
        self, case_id: str, correlation_id: str | None = None
    ) -> None: ...


class RabbitPublisher:
    """Lazily-connected RabbitMQ publisher using publisher confirms.

    Publish failures close the cached connection so the next call reconnects.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        topology: QueueTopology | None = None,
        connection_factory: Callable[[Any], Any] | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._topology = topology or QueueTopology()
        self._connection_factory = connection_factory
        self._connection: Any = None
        self._channel: Any = None
        self._lock = threading.Lock()

    def _ensure_channel(self) -> Any:
        if self._channel is not None and getattr(self._channel, "is_open", True):
            return self._channel
        parameters = pika.URLParameters(self._settings.rabbitmq_url)
        parameters.socket_timeout = 5
        connection = (
            self._connection_factory(parameters)
            if self._connection_factory is not None
            else pika.BlockingConnection(parameters)
        )
        channel = connection.channel()
        channel.confirm_delivery()
        declare_topology(channel, self._topology)
        self._connection = connection
        self._channel = channel
        return channel

    def _publish(self, job: JobMessage) -> None:
        body, properties = job.to_amqp()
        with self._lock:
            try:
                channel = self._ensure_channel()
                channel.basic_publish(
                    exchange=MAIN_EXCHANGE,
                    routing_key=job.routing_key,
                    body=body,
                    properties=properties,
                    mandatory=True,
                )
            except Exception as exc:
                logger.error(
                    "job publish failed",
                    extra={
                        "job_type": job.job_type,
                        "correlation_id": job.correlation_id,
                        "error": type(exc).__name__,
                    },
                )
                self.close()
                raise PublisherError(f"failed to publish {job.job_type}: {exc}") from exc

    def publish_scoring_job(self, transaction_id: str, correlation_id: str | None = None) -> None:
        """Publish a transaction scoring job."""
        self._publish(build_scoring_job(transaction_id, correlation_id))

    def publish_investigation_job(self, case_id: str, correlation_id: str | None = None) -> None:
        """Publish a case investigation job."""
        self._publish(build_investigation_job(case_id, correlation_id))

    def close(self) -> None:
        """Close the cached channel and connection, ignoring close errors."""
        channel, connection = self._channel, self._connection
        self._channel = None
        self._connection = None
        for resource in (channel, connection):
            if resource is None:
                continue
            try:
                if getattr(resource, "is_open", False):
                    resource.close()
            except Exception:
                logger.warning("error while closing publisher resource")

    def __enter__(self) -> RabbitPublisher:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


_publisher: RabbitPublisher | None = None
_publisher_lock = threading.Lock()


def get_publisher() -> RabbitPublisher:
    """Return the process-wide publisher (FastAPI dependency)."""
    global _publisher
    with _publisher_lock:
        if _publisher is None:
            _publisher = RabbitPublisher()
        return _publisher


def reset_publisher() -> None:
    """Close and clear the process-wide publisher (used by tests and shutdown)."""
    global _publisher
    with _publisher_lock:
        if _publisher is not None:
            _publisher.close()
        _publisher = None
