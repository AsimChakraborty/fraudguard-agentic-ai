"""Shared fixtures for API/service integration tests against an in-memory SQLite DB."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings, get_settings
from app.core.enums import Role
from app.core.security import create_access_token
from app.db.base import Base
from app.db.session import get_db
from app.main import create_app
from app.messaging.publisher import get_publisher


@dataclass
class FakePublisher:
    """In-memory publisher recording published jobs instead of using RabbitMQ."""

    scoring_jobs: list[dict[str, str | None]] = field(default_factory=list)
    investigation_jobs: list[dict[str, str | None]] = field(default_factory=list)
    fail: bool = False

    def publish_scoring_job(self, transaction_id: str, correlation_id: str | None = None) -> None:
        if self.fail:
            raise RuntimeError("broker unavailable")
        self.scoring_jobs.append(
            {"transaction_id": transaction_id, "correlation_id": correlation_id}
        )

    def publish_investigation_job(self, case_id: str, correlation_id: str | None = None) -> None:
        if self.fail:
            raise RuntimeError("broker unavailable")
        self.investigation_jobs.append({"case_id": case_id, "correlation_id": correlation_id})


@pytest.fixture
def fake_publisher() -> FakePublisher:
    return FakePublisher()


@pytest.fixture
def db_engine() -> Iterator[Engine]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def db_session_factory(db_engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)


@pytest.fixture
def db_session(db_session_factory: sessionmaker[Session]) -> Iterator[Session]:
    session = db_session_factory()
    yield session
    session.close()


@pytest.fixture
def test_settings() -> Settings:
    return Settings(_env_file=None, rate_limit_per_minute=10_000)


@pytest.fixture
def app(
    db_session: Session,
    test_settings: Settings,
    fake_publisher: FakePublisher,
):
    application = create_app(test_settings)

    def override_get_db() -> Iterator[Session]:
        yield db_session

    application.dependency_overrides[get_db] = override_get_db
    application.dependency_overrides[get_publisher] = lambda: fake_publisher
    return application


@pytest.fixture
def client(app) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def make_auth_headers():
    settings = get_settings()

    def _make(role: Role | str, subject: str = "test_user") -> dict[str, str]:
        token = create_access_token(subject, Role(role), settings=settings)
        return {"Authorization": f"Bearer {token}"}

    return _make
