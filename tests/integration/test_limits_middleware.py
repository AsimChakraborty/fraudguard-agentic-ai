from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.enums import Role
from app.core.security import create_access_token
from app.db.session import get_db
from app.main import create_app


def _app_with_limits(db_session, *, rate_limit: int = 100, max_bytes: int = 65_536):
    settings = Settings(
        _env_file=None,
        rate_limit_per_minute=rate_limit,
        max_request_body_bytes=max_bytes,
    )
    application = create_app(settings)

    def override_get_db():
        yield db_session

    application.dependency_overrides[get_db] = override_get_db
    return application


def test_rate_limit_returns_429_after_threshold(db_session):
    application = _app_with_limits(db_session, rate_limit=2)
    with TestClient(application) as client:
        assert client.get("/api/v1/transactions/x").status_code == 401
        assert client.get("/api/v1/transactions/x").status_code == 401
        response = client.get("/api/v1/transactions/x")
        assert response.status_code == 429
        assert response.json()["detail"] == "rate limit exceeded"


def test_health_and_ready_are_exempt_from_rate_limit(db_session):
    application = _app_with_limits(db_session, rate_limit=1)
    with TestClient(application) as client:
        for _ in range(3):
            assert client.get("/health").status_code == 200


def test_request_body_over_limit_returns_413(db_session):
    application = _app_with_limits(db_session, max_bytes=50)
    token = create_access_token("tester", Role.API_CLIENT)
    with TestClient(application) as client:
        response = client.post(
            "/api/v1/transactions",
            json={
                "transaction_id": "txn_demo_1001",
                "customer_id": "customer_demo_101",
                "amount": 4500.00,
                "currency": "USD",
                "transaction_timestamp": "2026-12-24T08:00:00Z",
                "merchant_id": "merchant_demo_22",
                "merchant_category": "electronics",
                "payment_channel": "online",
                "country": "US",
                "device_id": "device_demo_77",
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 413
        assert response.json()["detail"] == "request body too large"
