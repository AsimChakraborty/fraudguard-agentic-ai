from datetime import UTC, datetime

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.enums import CaseStatus
from app.db.models import AuditEvent, InvestigationCase, InvestigationReport
from app.schemas.transaction import TransactionCreate
from app.services import case_service, transaction_service

VALID_TXN = {
    "transaction_id": "txn_case_1001",
    "customer_id": "customer_case_101",
    "amount": 9500.00,
    "currency": "USD",
    "transaction_timestamp": "2026-12-24T08:00:00Z",
    "merchant_id": "merchant_case_22",
    "merchant_category": "electronics",
    "payment_channel": "online",
    "country": "US",
    "device_id": "device_case_77",
}


def _seed_case(
    db: Session,
    transaction_id: str = "txn_case_1001",
    *,
    status: CaseStatus = CaseStatus.PENDING_HUMAN_REVIEW,
) -> InvestigationCase:
    txn_data = {**VALID_TXN, "transaction_id": transaction_id}
    transaction_service.submit_transaction(db, TransactionCreate(**txn_data))
    case = InvestigationCase(
        case_id=case_service.make_case_id(transaction_id),
        transaction_id=transaction_id,
        status=status,
    )
    db.add(case)
    db.commit()
    db.refresh(case)
    return case


def _seed_report(db: Session, case: InvestigationCase) -> InvestigationReport:
    report = InvestigationReport(
        case_id=case.case_id,
        agent_run_id="run_case_1",
        prompt_version="v1",
        report_json={
            "case_id": case.case_id,
            "transaction_id": case.transaction_id,
            "status": "escalate",
            "risk_summary": {"risk_score": 0.94},
            "findings": [],
            "policy_references": [],
        },
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    return report


def test_cases_require_authentication(client: TestClient):
    assert client.get("/api/v1/cases").status_code == 401
    assert client.get("/api/v1/cases/case_x").status_code == 401
    assert client.get("/api/v1/cases/case_x/report").status_code == 401
    review = client.post("/api/v1/cases/case_x/review", json={"outcome": "not_fraud"})
    assert review.status_code == 401


def test_list_cases_allows_read_roles_only(client: TestClient, make_auth_headers, db_session):
    _seed_case(db_session)
    for role in ("investigator", "auditor", "admin"):
        response = client.get("/api/v1/cases", headers=make_auth_headers(role))
        assert response.status_code == 200, role
        assert response.json()["total"] == 1
    for role in ("api_client", "ml_engineer"):
        response = client.get("/api/v1/cases", headers=make_auth_headers(role))
        assert response.status_code == 403, role


def test_list_cases_orders_filters_and_paginates(
    client: TestClient, make_auth_headers, db_session
):
    first = _seed_case(db_session, "txn_case_2001", status=CaseStatus.PENDING_HUMAN_REVIEW)
    second = _seed_case(db_session, "txn_case_2002", status=CaseStatus.PENDING_INVESTIGATION)
    third = _seed_case(db_session, "txn_case_2003", status=CaseStatus.PENDING_HUMAN_REVIEW)
    first.created_at = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)
    second.created_at = datetime(2026, 12, 21, 8, 0, tzinfo=UTC)
    third.created_at = datetime(2026, 12, 22, 8, 0, tzinfo=UTC)
    db_session.commit()

    headers = make_auth_headers("investigator")
    response = client.get("/api/v1/cases?limit=2&offset=0", headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 3
    assert body["limit"] == 2
    assert body["offset"] == 0
    assert [item["case_id"] for item in body["items"]] == [third.case_id, second.case_id]

    page2 = client.get("/api/v1/cases?limit=2&offset=2", headers=headers).json()
    assert [item["case_id"] for item in page2["items"]] == [first.case_id]

    filtered = client.get("/api/v1/cases?status=pending_human_review", headers=headers).json()
    assert filtered["total"] == 2
    assert {item["case_id"] for item in filtered["items"]} == {first.case_id, third.case_id}


def test_list_cases_rejects_invalid_query_parameters(client: TestClient, make_auth_headers):
    headers = make_auth_headers("investigator")
    assert client.get("/api/v1/cases?limit=0", headers=headers).status_code == 422
    assert client.get("/api/v1/cases?limit=101", headers=headers).status_code == 422
    assert client.get("/api/v1/cases?offset=-1", headers=headers).status_code == 422
    assert client.get("/api/v1/cases?status=bogus", headers=headers).status_code == 422


def test_get_case_and_report(client: TestClient, make_auth_headers, db_session):
    case = _seed_case(db_session)
    headers = make_auth_headers("auditor")

    response = client.get(f"/api/v1/cases/{case.case_id}", headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert body["case_id"] == case.case_id
    assert body["transaction_id"] == case.transaction_id
    assert body["status"] == "pending_human_review"
    assert body["assigned_reviewer_id"] is None
    assert body["reviewed_at"] is None
    assert body["review_notes"] is None

    missing_report = client.get(f"/api/v1/cases/{case.case_id}/report", headers=headers)
    assert missing_report.status_code == 404

    _seed_report(db_session, case)
    report_response = client.get(f"/api/v1/cases/{case.case_id}/report", headers=headers)
    assert report_response.status_code == 200
    report = report_response.json()
    assert report["case_id"] == case.case_id
    assert report["agent_run_id"] == "run_case_1"
    assert report["prompt_version"] == "v1"
    assert report["report_json"]["status"] == "escalate"


def test_case_endpoints_return_404_for_unknown_case(client: TestClient, make_auth_headers):
    headers = make_auth_headers("investigator")
    assert client.get("/api/v1/cases/case_missing", headers=headers).status_code == 404
    assert client.get("/api/v1/cases/case_missing/report", headers=headers).status_code == 404
    assert (
        client.post(
            "/api/v1/cases/case_missing/review",
            json={"outcome": "not_fraud"},
            headers=headers,
        ).status_code
        == 404
    )


def test_review_records_outcome_and_audit_event(
    client: TestClient, make_auth_headers, db_session
):
    case = _seed_case(db_session)
    headers = make_auth_headers("investigator", subject="investigator_jane")

    response = client.post(
        f"/api/v1/cases/{case.case_id}/review",
        json={"outcome": "confirmed_fraud", "review_notes": "  Device reused across 4 accounts  "},
        headers=headers,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "confirmed_fraud"
    assert body["assigned_reviewer_id"] == "investigator_jane"
    assert body["review_notes"] == "Device reused across 4 accounts"
    assert body["reviewed_at"] is not None

    db_session.expire_all()
    stored = case_service.get_case(db_session, case.case_id)
    assert stored is not None
    assert stored.status is CaseStatus.CONFIRMED_FRAUD
    assert stored.assigned_reviewer_id == "investigator_jane"
    assert stored.review_notes == "Device reused across 4 accounts"

    events = (
        db_session.query(AuditEvent)
        .filter(AuditEvent.event_type == "review_recorded")
        .all()
    )
    assert len(events) == 1
    event = events[0]
    assert event.actor_type == "human"
    assert event.actor_id == "investigator_jane"
    assert event.case_id == case.case_id
    assert event.transaction_id == case.transaction_id
    assert event.event_metadata == {
        "outcome": "confirmed_fraud",
        "previous_status": "pending_human_review",
        "notes_present": True,
    }
    assert "Device reused" not in str(event.event_metadata)


def test_review_accepts_all_final_outcomes(client: TestClient, make_auth_headers, db_session):
    headers = make_auth_headers("investigator")
    for index, outcome in enumerate(("confirmed_fraud", "not_fraud", "inconclusive")):
        case = _seed_case(db_session, f"txn_case_30{index}")
        response = client.post(
            f"/api/v1/cases/{case.case_id}/review",
            json={"outcome": outcome},
            headers=headers,
        )
        assert response.status_code == 200, outcome
        assert response.json()["status"] == outcome
        assert response.json()["review_notes"] is None


def test_review_blank_notes_stored_as_null(client: TestClient, make_auth_headers, db_session):
    case = _seed_case(db_session)
    response = client.post(
        f"/api/v1/cases/{case.case_id}/review",
        json={"outcome": "inconclusive", "review_notes": "   "},
        headers=make_auth_headers("investigator"),
    )
    assert response.status_code == 200
    assert response.json()["review_notes"] is None


def test_review_twice_conflicts(client: TestClient, make_auth_headers, db_session):
    case = _seed_case(db_session)
    headers = make_auth_headers("investigator")
    first = client.post(
        f"/api/v1/cases/{case.case_id}/review",
        json={"outcome": "not_fraud"},
        headers=headers,
    )
    assert first.status_code == 200

    second = client.post(
        f"/api/v1/cases/{case.case_id}/review",
        json={"outcome": "confirmed_fraud"},
        headers=headers,
    )
    assert second.status_code == 409
    assert "pending_human_review" in second.json()["detail"]
    assert (
        db_session.query(AuditEvent).filter(AuditEvent.event_type == "review_recorded").count()
        == 1
    )


def test_review_rejects_case_not_pending_human_review(
    client: TestClient, make_auth_headers, db_session
):
    for status in (
        CaseStatus.PENDING_INVESTIGATION,
        CaseStatus.INVESTIGATING,
        CaseStatus.ERROR,
        CaseStatus.CONFIRMED_FRAUD,
    ):
        case = _seed_case(db_session, f"txn_case_{status.value}", status=status)
        response = client.post(
            f"/api/v1/cases/{case.case_id}/review",
            json={"outcome": "not_fraud"},
            headers=make_auth_headers("investigator"),
        )
        assert response.status_code == 409, status


def test_review_validates_payload(client: TestClient, make_auth_headers, db_session):
    case = _seed_case(db_session)
    headers = make_auth_headers("investigator")
    url = f"/api/v1/cases/{case.case_id}/review"
    assert client.post(url, json={}, headers=headers).status_code == 422
    pending = client.post(url, json={"outcome": "pending_human_review"}, headers=headers)
    assert pending.status_code == 422
    assert client.post(url, json={"outcome": "approved"}, headers=headers).status_code == 422
    assert (
        client.post(
            url, json={"outcome": "not_fraud", "extra": "x"}, headers=headers
        ).status_code
        == 422
    )
    assert (
        client.post(
            url, json={"outcome": "not_fraud", "review_notes": "x" * 2001}, headers=headers
        ).status_code
        == 422
    )


def test_review_allowed_for_investigator_only(client: TestClient, make_auth_headers, db_session):
    case = _seed_case(db_session)
    url = f"/api/v1/cases/{case.case_id}/review"
    for role in ("api_client", "ml_engineer", "auditor", "admin"):
        response = client.post(url, json={"outcome": "not_fraud"}, headers=make_auth_headers(role))
        assert response.status_code == 403, role


def test_transaction_submission_records_intake_audit_event(
    client: TestClient, make_auth_headers, db_session
):
    headers = {
        **make_auth_headers("api_client", subject="client_acme"),
        "X-Correlation-ID": "corr-intake-1",
    }
    response = client.post("/api/v1/transactions", json=VALID_TXN, headers=headers)
    assert response.status_code == 201
    events = (
        db_session.query(AuditEvent)
        .filter(AuditEvent.event_type == "transaction_received")
        .all()
    )
    assert len(events) == 1
    event = events[0]
    assert event.actor_type == "api_client"
    assert event.actor_id == "client_acme"
    assert event.transaction_id == "txn_case_1001"
    assert event.event_metadata == {
        "correlation_id": "corr-intake-1",
        "merchant_category": "electronics",
        "payment_channel": "online",
        "country": "US",
    }


def test_duplicate_submission_does_not_duplicate_intake_audit(
    client: TestClient, make_auth_headers, db_session
):
    headers = make_auth_headers("api_client")
    client.post("/api/v1/transactions", json=VALID_TXN, headers=headers)
    client.post("/api/v1/transactions", json=VALID_TXN, headers=headers)
    count = (
        db_session.query(AuditEvent)
        .filter(AuditEvent.event_type == "transaction_received")
        .count()
    )
    assert count == 1
