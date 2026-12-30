from datetime import UTC, datetime
from decimal import Decimal

from fastapi.testclient import TestClient

from app.db.models import Prediction, Transaction
from app.services import readiness

VALID = {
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
}


def test_health_is_public(client: TestClient):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_ready_reports_ok_when_dependencies_available(client: TestClient, monkeypatch):
    monkeypatch.setattr(readiness, "check_database", lambda *a, **k: None)
    monkeypatch.setattr(readiness, "check_rabbitmq", lambda *a, **k: None)
    monkeypatch.setattr(readiness, "check_qdrant", lambda *a, **k: None)
    response = client.get("/ready")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "checks": {"database": "ok", "rabbitmq": "ok", "qdrant": "ok"},
    }


def test_ready_reports_503_when_dependency_unavailable(client: TestClient, monkeypatch):
    monkeypatch.setattr(readiness, "check_database", lambda *a, **k: None)
    monkeypatch.setattr(readiness, "check_qdrant", lambda *a, **k: None)

    def failing_rabbitmq(*args, **kwargs):
        raise ConnectionError("broker down")

    monkeypatch.setattr(readiness, "check_rabbitmq", failing_rabbitmq)
    response = client.get("/ready")
    assert response.status_code == 503
    assert response.json()["status"] == "not_ready"
    assert response.json()["checks"]["rabbitmq"] == "unavailable"


def test_submit_requires_authentication(client: TestClient):
    response = client.post("/api/v1/transactions", json=VALID)
    assert response.status_code == 401


def test_submit_rejects_unauthorized_role(client: TestClient, make_auth_headers):
    response = client.post(
        "/api/v1/transactions", json=VALID, headers=make_auth_headers("auditor")
    )
    assert response.status_code == 403


def test_submit_persists_transaction(client: TestClient, make_auth_headers, db_session):
    response = client.post(
        "/api/v1/transactions", json=VALID, headers=make_auth_headers("api_client")
    )
    assert response.status_code == 201
    assert response.json() == {
        "transaction_id": "txn_demo_1001",
        "status": "accepted",
        "message": "Transaction stored for fraud scoring",
    }
    stored = db_session.query(Transaction).filter_by(transaction_id="txn_demo_1001").one()
    assert stored.customer_id == "customer_demo_101"
    assert Decimal(stored.amount) == Decimal("4500.00")


def test_admin_can_submit_transaction(client: TestClient, make_auth_headers):
    response = client.post(
        "/api/v1/transactions", json=VALID, headers=make_auth_headers("admin")
    )
    assert response.status_code == 201


def test_duplicate_identical_submission_is_idempotent(
    client: TestClient, make_auth_headers, db_session
):
    headers = make_auth_headers("api_client")
    first = client.post("/api/v1/transactions", json=VALID, headers=headers)
    second = client.post("/api/v1/transactions", json=VALID, headers=headers)

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["status"] == "duplicate"
    assert db_session.query(Transaction).count() == 1


def test_duplicate_with_changed_data_conflicts(client: TestClient, make_auth_headers, db_session):
    headers = make_auth_headers("api_client")
    client.post("/api/v1/transactions", json=VALID, headers=headers)
    response = client.post(
        "/api/v1/transactions", json={**VALID, "amount": 5000.00}, headers=headers
    )
    assert response.status_code == 409
    assert db_session.query(Transaction).count() == 1


def test_malformed_payload_returns_422(client: TestClient, make_auth_headers):
    headers = make_auth_headers("api_client")
    missing = client.post("/api/v1/transactions", json={"transaction_id": "x"}, headers=headers)
    assert missing.status_code == 422
    assert (
        client.post(
            "/api/v1/transactions",
            json={**VALID, "amount": -5},
            headers=headers,
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/transactions",
            json={**VALID, "unexpected": "field"},
            headers=headers,
        ).status_code
        == 422
    )


def test_get_transaction_returns_stored_record(client: TestClient, make_auth_headers):
    headers = make_auth_headers("api_client")
    client.post("/api/v1/transactions", json=VALID, headers=headers)

    response = client.get("/api/v1/transactions/txn_demo_1001", headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert body["transaction_id"] == "txn_demo_1001"
    assert body["customer_id"] == "customer_demo_101"
    assert body["amount"] == "4500.00"
    assert body["payment_channel"] == "online"
    assert "created_at" in body


def test_get_transaction_unknown_returns_404(client: TestClient, make_auth_headers):
    response = client.get("/api/v1/transactions/missing", headers=make_auth_headers("api_client"))
    assert response.status_code == 404


def test_get_transaction_allows_read_roles(client: TestClient, make_auth_headers):
    submit_headers = make_auth_headers("api_client")
    client.post("/api/v1/transactions", json=VALID, headers=submit_headers)
    for role in ("investigator", "auditor", "admin", "api_client"):
        response = client.get("/api/v1/transactions/txn_demo_1001", headers=make_auth_headers(role))
        assert response.status_code == 200, role


def test_get_transaction_rejects_ml_engineer_role(client: TestClient, make_auth_headers):
    submit_headers = make_auth_headers("api_client")
    client.post("/api/v1/transactions", json=VALID, headers=submit_headers)
    response = client.get(
        "/api/v1/transactions/txn_demo_1001", headers=make_auth_headers("ml_engineer")
    )
    assert response.status_code == 403


def test_prediction_not_available_returns_404(client: TestClient, make_auth_headers):
    headers = make_auth_headers("api_client")
    client.post("/api/v1/transactions", json=VALID, headers=headers)
    response = client.get("/api/v1/transactions/txn_demo_1001/prediction", headers=headers)
    assert response.status_code == 404


def test_prediction_returns_stored_score(client: TestClient, make_auth_headers, db_session):
    headers = make_auth_headers("api_client")
    client.post("/api/v1/transactions", json=VALID, headers=headers)
    db_session.add(
        Prediction(
            transaction_id="txn_demo_1001",
            model_name="LightGBM",
            model_version="1.0",
            risk_score=Decimal("0.94250"),
            threshold_version="v1",
            scored_at=datetime(2026, 12, 24, 9, 0, tzinfo=UTC),
        )
    )
    db_session.commit()

    response = client.get("/api/v1/transactions/txn_demo_1001/prediction", headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert body["transaction_id"] == "txn_demo_1001"
    assert body["model_name"] == "LightGBM"
    assert body["model_version"] == "1.0"
    assert body["risk_score"] == 0.9425
    assert body["threshold_version"] == "v1"
    assert body["prediction_status"] == "scored"


def test_prediction_unknown_transaction_returns_404(client: TestClient, make_auth_headers):
    response = client.get(
        "/api/v1/transactions/missing/prediction", headers=make_auth_headers("api_client")
    )
    assert response.status_code == 404


def test_prediction_requires_authentication(client: TestClient):
    assert client.get("/api/v1/transactions/x/prediction").status_code == 401


def test_submit_publishes_scoring_job_with_correlation_id(
    client: TestClient, make_auth_headers, fake_publisher
):
    headers = {**make_auth_headers("api_client"), "X-Correlation-ID": "corr-api-1"}
    response = client.post("/api/v1/transactions", json=VALID, headers=headers)

    assert response.status_code == 201
    assert response.headers["X-Correlation-ID"] == "corr-api-1"
    assert fake_publisher.scoring_jobs == [
        {"transaction_id": "txn_demo_1001", "correlation_id": "corr-api-1"}
    ]


def test_submit_generates_correlation_id_when_missing(
    client: TestClient, make_auth_headers, fake_publisher
):
    response = client.post(
        "/api/v1/transactions", json=VALID, headers=make_auth_headers("api_client")
    )
    assert response.status_code == 201
    generated = response.headers["X-Correlation-ID"]
    assert generated
    assert fake_publisher.scoring_jobs[0]["correlation_id"] == generated


def test_conflict_does_not_publish_job(client: TestClient, make_auth_headers, fake_publisher):
    headers = make_auth_headers("api_client")
    client.post("/api/v1/transactions", json=VALID, headers=headers)
    response = client.post(
        "/api/v1/transactions", json={**VALID, "amount": 5000.00}, headers=headers
    )
    assert response.status_code == 409
    assert len(fake_publisher.scoring_jobs) == 1


def test_publish_failure_returns_503_and_is_retryable(
    client: TestClient, make_auth_headers, fake_publisher, db_session
):
    headers = make_auth_headers("api_client")
    fake_publisher.fail = True

    response = client.post("/api/v1/transactions", json=VALID, headers=headers)
    assert response.status_code == 503
    assert "retry submission" in response.json()["detail"]
    assert db_session.query(Transaction).count() == 1
    assert fake_publisher.scoring_jobs == []

    fake_publisher.fail = False
    retry = client.post("/api/v1/transactions", json=VALID, headers=headers)
    assert retry.status_code == 200
    assert retry.json()["status"] == "duplicate"
    assert len(fake_publisher.scoring_jobs) == 1
    assert db_session.query(Transaction).count() == 1
