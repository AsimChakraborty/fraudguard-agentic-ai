import json
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from app.core import metrics

ROOT = Path(__file__).resolve().parents[2]


def test_compose_defines_full_stack_with_healthchecks_and_volumes():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    for name in ("postgres", "rabbitmq", "qdrant", "api", "scoring-worker", "investigation-worker"):
        assert name in services, name

    assert services["postgres"]["image"] == "postgres:16"
    assert services["postgres"]["healthcheck"]["test"]
    assert services["rabbitmq"]["healthcheck"]["test"]
    for name in ("postgres", "rabbitmq", "qdrant", "api"):
        assert services[name]["healthcheck"]["test"], name

    api = services["api"]
    assert api["build"]["dockerfile"] == "docker/Dockerfile"
    assert "alembic upgrade head" in " ".join(api["command"])
    env = api["environment"]
    assert env["DATABASE_URL"].endswith("@postgres:5432/fraudguard")
    assert env["RABBITMQ_URL"].endswith("@rabbitmq:5672/")
    assert env["QDRANT_URL"] == "http://qdrant:6333"
    assert env["RABBITMQ_MANAGEMENT_URL"] == "http://rabbitmq:15672"
    assert set(services["scoring-worker"]["depends_on"]) >= {"postgres", "rabbitmq"}
    assert set(services["investigation-worker"]["depends_on"]) >= {
        "postgres",
        "rabbitmq",
        "qdrant",
    }
    assert services["policy-ingest"]["profiles"] == ["tools"]
    assert {"postgres_data", "rabbitmq_data", "qdrant_data"} <= set(compose["volumes"])


def test_dockerfile_is_multi_stage_and_runs_as_non_root():
    dockerfile = (ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
    assert dockerfile.count("FROM ") >= 2
    assert "uv sync --frozen --no-dev" in dockerfile
    assert "--extra ml --extra rag" in dockerfile
    assert "USER app" in dockerfile
    assert "EXPOSE 8000" in dockerfile
    assert "COPY ui ./ui" in dockerfile


def test_dockerignore_excludes_env_and_venv():
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert ".env" in ignored
    assert ".venv" in ignored


def test_grafana_dashboard_json_is_valid_and_covers_required_signals():
    dashboard = json.loads((ROOT / "docker" / "grafana-dashboard.json").read_text(encoding="utf-8"))
    assert dashboard["uid"]
    assert dashboard["title"]
    panels = dashboard["panels"]
    assert len(panels) >= 8
    exprs = " ".join(
        target["expr"] for panel in panels for target in panel.get("targets", [])
    )
    for metric in (
        "fraudguard_http_requests_total",
        "fraudguard_http_request_errors_total",
        "fraudguard_http_request_duration_seconds_bucket",
        "fraudguard_predictions_total",
        "fraudguard_rabbitmq_queue_depth",
        "fraudguard_worker_messages_total",
        "fraudguard_worker_dlq_total",
        "fraudguard_agent_runs_total",
        "fraudguard_tool_calls_total",
        "fraudguard_llm_requests_total",
    ):
        assert metric in exprs, metric


def test_metrics_endpoint_is_public_and_exposes_series(client: TestClient, monkeypatch):
    monkeypatch.setattr(metrics, "refresh_queue_depth_gauge", lambda *a, **k: True)
    response = client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    body = response.text
    assert "fraudguard_http_requests_total" in body
    assert "fraudguard_predictions_total" in body
    assert "fraudguard_rabbitmq_queue_depth" in body


def test_metrics_middleware_records_paths_and_statuses(
    client: TestClient, make_auth_headers, monkeypatch
):
    monkeypatch.setattr(metrics, "refresh_queue_depth_gauge", lambda *a, **k: True)
    before = metrics.HTTP_REQUESTS_TOTAL.labels(
        method="GET", path="/api/v1/cases/{case_id}", status="404"
    )._value.get()
    response = client.get(
        "/api/v1/cases/case_missing_metrics",
        headers=make_auth_headers("investigator"),
    )
    assert response.status_code == 404
    after = metrics.HTTP_REQUESTS_TOTAL.labels(
        method="GET", path="/api/v1/cases/{case_id}", status="404"
    )._value.get()
    assert after == before + 1
    errors_before = metrics.HTTP_REQUEST_ERRORS_TOTAL.labels(
        method="GET", path="/api/v1/cases/{case_id}"
    )._value.get()
    client.get("/api/v1/cases/case_missing_metrics", headers=make_auth_headers("investigator"))
    errors_after = metrics.HTTP_REQUEST_ERRORS_TOTAL.labels(
        method="GET", path="/api/v1/cases/{case_id}"
    )._value.get()
    assert errors_after == errors_before + 1


def test_metrics_endpoint_is_not_rate_limited(app, client):
    for _ in range(5):
        assert client.get("/metrics").status_code == 200


def test_queue_depth_refresh_uses_management_api(monkeypatch):
    calls = []

    class FakeResponse:
        status_code = 200
        json_data = {"messages_ready": 7}

        def json(self):
            return self.json_data

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, headers=None):
            calls.append((url, headers))
            return FakeResponse()

    monkeypatch.setattr(metrics.httpx, "Client", FakeClient)
    assert metrics.refresh_queue_depth_gauge()
    assert len(calls) == len(metrics.queue_names())
    assert calls[0][0].startswith("http://localhost:15672/api/queues/")
    assert calls[0][1]["Authorization"].startswith("Basic ")
    assert metrics.QUEUE_DEPTH.labels(queue="fraudguard.scoring")._value.get() == 7


def test_queue_depth_refresh_fails_softly_when_rabbitmq_is_down(monkeypatch):
    class BrokenClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, headers=None):
            raise ConnectionError("management api down")

    monkeypatch.setattr(metrics.httpx, "Client", BrokenClient)
    assert metrics.refresh_queue_depth_gauge() is False
