# Phase 7 — Docker Compose, Observability & Failure Testing

Status: implemented and covered by automated config/metrics/failure tests;
`docker compose up` end-to-end has not been executed in this environment.
Date: December 29, 2026
Related plan: `doc/implementation-plan.md` § Phase 7
Related spec: `doc/spec.md` §6, §11, §14, §15

## Goal

Provide a one-command local stack (Postgres + RabbitMQ + Qdrant + API + both
workers), Prometheus metrics with a Grafana dashboard, a load-test script, and
resilience proof through failure-injection tests.

## What was built

| File | Responsibility |
|---|---|
| `docker/Dockerfile` | Multi-stage build on `ghcr.io/astral-sh/uv:python3.12-bookworm-slim`; `uv sync --frozen --no-dev --extra ml --extra rag`; non-root `app` user; shared image, different entrypoints per service. |
| `.dockerignore` | Keeps `.env`, `.venv`, tests, data, docs, and model notebooks out of the build context. |
| `docker-compose.yml` | `postgres:16`, `rabbitmq:3-management`, `qdrant/qdrant`, `api` (runs `alembic upgrade head` before uvicorn), `scoring-worker`, `investigation-worker`; infra + API healthchecks, named volumes, `depends_on` conditions, service-name URLs, `policy-ingest` one-off under `--profile tools`. |
| `app/core/metrics.py` | Prometheus counters/histograms/gauges, `MetricsMiddleware` (route-template labels, latency, error status), worker/agent/tool/LLM helper recorders, `refresh_queue_depth_gauge` via RabbitMQ management API. |
| `app/api/routes/health.py` | Public `GET /metrics` (excluded from rate limiting and HTTP metrics self-counting) returns Prometheus exposition text after refreshing queue depths. |
| `app/core/config.py`, `.env.example` | Added `RABBITMQ_MANAGEMENT_URL` (default `http://localhost:15672`). |
| `workers/scoring_worker.py`, `workers/investigation_worker.py` | Emit prediction distribution, worker message outcomes, retries, DLQ counts, agent run status/duration. |
| `agents/tools/base.py`, `agents/llm.py` | Emit tool call counts/latency and Groq LLM request latency/errors. |
| `docker/grafana-dashboard.json` | Importable dashboard: API rate/errors/p95, predictions by risk band, alert rate, queue depth, worker throughput, retries/DLQ, agent runs, tool success rate, LLM latency/errors. |
| `scripts/load_test.py` | Concurrent submission load test with status counts and avg/p50/p95/p99 latency. |
| `tests/integration/test_deployment_config.py` | Compose services/healthchecks/env wiring, Dockerfile non-root/multi-stage, dashboard JSON and required metrics, `/metrics` exposure, middleware path/status labels, queue-depth refresh success/failure. |

## Metric names

| Metric | Type | Labels |
|---|---|---|
| `fraudguard_http_requests_total` | Counter | `method`, `path`, `status` |
| `fraudguard_http_request_errors_total` | Counter | `method`, `path` |
| `fraudguard_http_request_duration_seconds` | Histogram | `method`, `path` |
| `fraudguard_predictions_total` | Counter | `risk_band` |
| `fraudguard_worker_messages_total` | Counter | `queue`, `status` |
| `fraudguard_worker_retries_total` | Counter | `queue` |
| `fraudguard_worker_dlq_total` | Counter | `queue` |
| `fraudguard_rabbitmq_queue_depth` | Gauge | `queue` |
| `fraudguard_agent_runs_total` | Counter | `status` |
| `fraudguard_agent_run_duration_seconds` | Histogram | — |
| `fraudguard_tool_calls_total` | Counter | `tool`, `status` |
| `fraudguard_tool_call_duration_seconds` | Histogram | `tool` |
| `fraudguard_llm_requests_total` | Counter | `status` |
| `fraudguard_llm_request_duration_seconds` | Histogram | — |

Alert rate is derived in Grafana as
`fraudguard_predictions_total{risk_band="investigation"} / sum(fraudguard_predictions_total)`.

## Commands

```bash
docker compose up --build -d
docker compose --profile tools run --rm policy-ingest
docker compose ps
docker compose logs -f api scoring-worker investigation-worker
curl http://localhost:8000/health
curl http://localhost:8000/ready
curl http://localhost:8000/metrics
```

Local (non-container) load test:

```bash
uv run python scripts/load_test.py --count 100 --concurrency 10
```

Optional monitoring: scrape `http://<api-host>:8000/metrics` with Prometheus and
import `docker/grafana-dashboard.json` into Grafana (datasource variable
`datasource`, expected to be Prometheus).

## Failure-injection coverage

Failure paths are covered by existing and new tests: broker unavailable on API
publish (503 + retryable), duplicate delivery idempotency, invalid message DLQ,
retry enqueue failure DLQ, retry exhaustion DLQ, worker mid-job failure state
reset (`agent_state_service`), Groq timeout/rate-limit classification and bounded
retry, Qdrant unavailable fallback, and RabbitMQ management API outage falling
back without breaking `/metrics`.

## Verification

```bash
uv run ruff check .          # All checks passed!
uv run pytest -q             # 236 passed
uv run alembic upgrade head  # applied 0003_case_review_fields on local Postgres
```

## Known limitations

- `docker compose up` and the full containerised submit → report → review path
  were not run in this environment; automated tests validate compose syntax,
  wiring, image definition, dashboard, metrics, and failure paths.
- No Prometheus/Grafana containers are included in `docker-compose.yml`; the
  dashboard JSON is provided for an existing monitoring stack.
- The image includes the `rag` extra (Sentence Transformers), which makes it
  large and downloads the embedding model on first use; pre-bake the model cache
  for offline deployments.
- Queue-depth refresh is synchronous on `/metrics` scrape with a 1s timeout;
  a sustained RabbitMQ management API outage leaves last-known values in place.

## Next steps

1. Run `docker compose up --build`, ingest policies with the tools profile, and
   verify the full workflow in containers.
2. Phase 8 — evaluation suite, documentation polish, and release checks.
