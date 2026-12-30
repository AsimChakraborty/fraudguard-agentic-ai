"""Dependency readiness checks for PostgreSQL, RabbitMQ, and Qdrant."""

from __future__ import annotations

import pika
from qdrant_client import QdrantClient

from app.core.config import Settings, get_settings
from app.db.session import check_database_connection


def check_database(settings: Settings | None = None) -> None:
    """Verify PostgreSQL connectivity by running `SELECT 1`."""
    check_database_connection(settings)


def check_rabbitmq(settings: Settings | None = None) -> None:
    """Verify RabbitMQ connectivity by opening and closing a short-lived connection."""
    resolved = settings or get_settings()
    parameters = pika.URLParameters(resolved.rabbitmq_url)
    parameters.socket_timeout = 2
    parameters.connection_attempts = 1
    connection = pika.BlockingConnection(parameters)
    try:
        pass
    finally:
        if connection.is_open:
            connection.close()


def check_qdrant(settings: Settings | None = None) -> None:
    """Verify Qdrant connectivity by listing collections on a short-lived client."""
    resolved = settings or get_settings()
    client = QdrantClient(
        url=resolved.qdrant_url,
        api_key=resolved.qdrant_api_key or None,
        timeout=2,
    )
    try:
        client.get_collections()
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            close()
