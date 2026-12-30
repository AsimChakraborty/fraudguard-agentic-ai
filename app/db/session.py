"""Database engine and session helpers."""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings

_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None


def get_engine(settings: Settings | None = None) -> Engine:
    """Return the process-wide SQLAlchemy engine for the configured database."""
    global _engine
    if _engine is None:
        resolved = settings or get_settings()
        _engine = create_engine(resolved.database_url, pool_pre_ping=True, future=True)
    return _engine


def get_session_factory(settings: Settings | None = None) -> sessionmaker[Session]:
    """Return the process-wide session factory bound to the engine."""
    global _session_factory
    if _session_factory is None:
        _session_factory = sessionmaker(
            bind=get_engine(settings), autoflush=False, expire_on_commit=False
        )
    return _session_factory


def reset_database_state() -> None:
    """Dispose the cached engine and factory (used by tests and after config changes)."""
    global _engine, _session_factory
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _session_factory = None


def get_db() -> Iterator[Session]:
    """FastAPI dependency yielding a request-scoped session."""
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


def check_database_connection(settings: Settings | None = None) -> None:
    """Execute a lightweight `SELECT 1` to verify database connectivity.

    Raises:
        Exception: Any driver/connection error, so callers can report degraded readiness.
    """
    resolved = settings or get_settings()
    connect_args = {"connect_timeout": 2} if resolved.database_url.startswith("postgresql") else {}
    engine = create_engine(resolved.database_url, connect_args=connect_args, future=True)
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    finally:
        engine.dispose()
