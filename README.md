# FraudGuard

Agentic AI fraud detection and investigation platform. FraudGuard accepts card
transaction events, scores them with a trained LightGBM model through an
asynchronous RabbitMQ pipeline, creates investigation cases for high-risk
transactions, runs a bounded LangGraph agent that gathers evidence and searches a
Qdrant policy knowledge base, writes a structured investigation report with
citations, and lets a human investigator record the final outcome with a full
audit trail.

> All data in this project is synthetic. Do not use real customer, card, or
> payment data.

## Contents

- [How it works](#how-it-works)
- [Project structure](#project-structure)
- [Prerequisites](#prerequisites)
- [Quick start with Docker Compose](#quick-start-with-docker-compose)
- [Run locally with uv](#run-locally-with-uv)
- [Browser console (PWA)](#browser-console-pwa)
- [Environment variables](#environment-variables)
- [Authentication and roles](#authentication-and-roles)
- [API reference and examples](#api-reference-and-examples)
- [Full workflow walkthrough](#full-workflow-walkthrough)
- [Model, features, and thresholds](#model-features-and-thresholds)
- [Metrics and observability](#metrics-and-observability)
- [Tests, lint, and scripts](#tests-lint-and-scripts)
- [Troubleshooting](#troubleshooting)
- [Known limitations](#known-limitations)
- [Documentation](#documentation)

## How it works

```
Client
  |  POST /api/v1/transactions (JWT)
  v
FastAPI API ---- stores transaction (PostgreSQL)
  |               writes transaction_received audit event
  |  publishes scoring job (RabbitMQ, X-Correlation-ID)
  v
fraudguard.scoring queue
  v
Scoring worker ---- LightGBM model + versioned thresholds
  |                 stores prediction + prediction_scored audit event
  |  risk band: normal / monitoring / investigation
  |  investigation -> creates case + case_created audit event
  v
fraudguard.investigation queue
  v
Investigation worker ---- LangGraph agent
  |  tools: transaction, customer history, aggregates, behavior, report
  |  policy search -> Qdrant (embedded sample policies)
  |  Groq LLM -> structured analysis
  |  validated report stored + report_created audit event
  v
Case status: pending_human_review
  v
Investigator ---- GET report, POST /api/v1/cases/{id}/review
                 writes review_recorded audit event
```

- PostgreSQL stores transactions, predictions, cases, reports, agent checkpoints,
  and audit events.
- RabbitMQ carries jobs with durable queues, retry queues with exponential
  backoff, and dead-letter queues.
- Qdrant stores embedded policy chunks for retrieval-augmented reports.
- Groq provides the LLM analysis step (`GROQ_API_KEY` required for live runs).
- Prometheus metrics are exposed at `/metrics`; a Grafana dashboard JSON is in
  `docker/grafana-dashboard.json`.

## Project structure

```
app/
  api/routes/         health, transactions, cases endpoints
  api/dependencies.py JWT auth and role dependencies
  core/               settings, security, middleware, metrics, thresholds, logging
  db/                 SQLAlchemy models and session helpers
  messaging/          RabbitMQ topology, messages, publisher
  schemas/            Pydantic request/response and report schemas
  services/           transaction, case, audit, scoring, readiness, agent state
agents/
  graph.py            LangGraph investigation workflow
  llm.py              Groq JSON client with timeout/retry
  prompts/            versioned prompts
  schemas.py          LLM analysis validation
  tools/              validated read/write agent tools
rag/
  chunking.py         policy document chunking
  embeddings.py       Sentence Transformers embedder
  ingestion.py        idempotent Qdrant ingestion
  retrieval.py        Qdrant policy retriever
workers/
  scoring_worker.py   scores transactions and routes risk bands
  investigation_worker.py runs the investigation agent
alembic/              database migrations (0001, 0002, 0003)
policies/
  sample_policies/    synthetic policy documents for RAG
  thresholds/v1.yaml  placeholder risk-routing thresholds
model/                trained LightGBM artifact, evaluation CSV, and standalone HTML tester (`index.html`)
logs/                 rotating JSON runtime logs (`api.log`, `scoring_worker.log`, `investigation_worker.log`, `error.log`; `.gitkeep` tracked)
ui/                   installable PWA console (vanilla HTML/CSS/JS)
scripts/              seed, model smoke, policy ingest, token, load test
docker/               Dockerfile and Grafana dashboard
docker-compose.yml    Postgres + RabbitMQ + Qdrant + API + workers
docs/                 phase-by-phase implementation notes
tests/                unit, integration, and evaluation tests
```

## Prerequisites

- Python 3.12 and [uv](https://docs.astral.sh/uv/)
- Docker Desktop (recommended) or local PostgreSQL 16, RabbitMQ 3, and Qdrant
- A Groq API key for live investigation agent runs (`GROQ_API_KEY`); without it
  the API and scoring worker still work, and investigation runs fail with an
  audited error path
- The existing model artifact at `model/LightGBM_gridsearch_model.joblib`
  (already in this repository)

## Quick start with Docker Compose

1. Create `.env` from the example and fill in `GROQ_API_KEY` and a strong
   `JWT_SECRET`:

   ```bash
   cp .env.example .env
   ```

   On Windows PowerShell: `Copy-Item .env.example .env`.

2. Build and start the full stack:

   ```bash
   docker compose up --build -d
   ```

   The API container applies Alembic migrations on start. The first build is
   large because the image installs the `ml` and `rag` extras (LightGBM,
   Sentence Transformers/torch).

3. Ingest the sample policies into Qdrant once:

   ```bash
   docker compose --profile tools run --rm policy-ingest
   ```

   Re-running is idempotent.

4. Verify health and metrics:

   ```bash
   curl http://localhost:8000/health
   curl http://localhost:8000/ready
   curl http://localhost:8000/metrics
   docker compose ps
   ```

   Services:

   | Service | URL / port |
   |---|---|
   | API | `http://localhost:8000` (docs at `/docs`) |
   | Browser console (PWA) | `http://localhost:8000/ui/` |
   | PostgreSQL | `localhost:5432` (`fraudguard` / `fraudguard`) |
   | RabbitMQ AMQP | `localhost:5672` (`fraudguard` / `fraudguard`) |
   | RabbitMQ management UI | `http://localhost:15672` (`fraudguard` / `fraudguard`) |
   | Qdrant | `http://localhost:6333` |

5. Mint development tokens and submit a transaction:

   ```bash
   uv run python scripts/issue_token.py --subject demo_client --role api_client
   ```

   Use the token in the [API examples](#api-reference-and-examples) below.

6. Stop the stack:

   ```bash
   docker compose down          # keep data volumes
   docker compose down -v       # also remove Postgres/RabbitMQ/Qdrant data
   ```

## Run locally with uv

Use this when you want hot reload and direct Python processes while dependencies
(Postgres, RabbitMQ, Qdrant) run in containers.

1. Install dependencies (full local setup):

   ```bash
   uv sync --extra ml --extra rag
   ```

   For API-only or lightweight work, `uv sync` is enough; add `--extra ml` to run
   model/scoring tests and workers, and `--extra rag` to ingest/embed policies.

2. Prepare `.env`:

   ```bash
   cp .env.example .env
   ```

   Set `GROQ_API_KEY` and a random `JWT_SECRET` (at least 32 bytes). The default
   URLs assume services on localhost.

3. Start infrastructure only:

   ```bash
   docker compose up -d postgres rabbitmq qdrant
   ```

   If you already run these services natively, skip this step and match the URLs
   in `.env`.

4. Apply database migrations:

   ```bash
   uv run alembic upgrade head
   ```

5. Ingest policies into Qdrant:

   ```bash
   uv run python -m scripts.ingest_policies
   ```

6. Start the API:

   ```bash
   uv run uvicorn app.main:app --reload --port 8000
   ```

7. Start both workers in separate terminals:

   ```bash
   uv run python -m workers.scoring_worker
   uv run python -m workers.investigation_worker
   ```

8. Mint a token and submit transactions:

   ```bash
   uv run python scripts/issue_token.py --subject demo_client --role api_client
   ```

## Browser console (PWA)

The API serves an installable, framework-free web console from `ui/` at
`http://localhost:8000/ui/` (the root `/` redirects there; Docker images include
`ui/`).

1. Mint a token for the role you want to exercise:

   ```bash
   uv run python scripts/issue_token.py --subject demo_client --role api_client
   uv run python scripts/issue_token.py --subject investigator_jane --role investigator
   ```

2. Open `http://localhost:8000/ui/`, paste the token, and enter the console.
   The token is kept in browser local storage and decoded client-side for
   subject, role, and expiry; it is only sent to this API.

What each role sees:

| Role | Views |
|---|---|
| `api_client` | Submit transaction (with prediction polling), transaction lookup |
| `investigator` | Case ledger, case dossier/report, review form, lookup |
| `auditor` | Case ledger and dossiers (read-only), lookup |
| `admin` | Submit, case ledger, lookup |

Files: `ui/index.html`, `ui/styles.css`, `ui/app.js`, `ui/manifest.webmanifest`,
`ui/sw.js` (cache `fraudguard-ui-v2`), `ui/icons/icon.svg`. The console features
a sticky translucent topbar with live status indicators, tabular numerals for
KPIs and case ledgers, and print styles for investigation dossiers. The service
worker caches the static shell only; API, `/health`, `/ready`, and `/metrics`
calls always go to the network, and live API calls pause while the browser is
offline. `POST /api/v1/cases/{id}/review` is still enforced server-side
(investigator only) regardless of what the UI shows. In Docker the image copies
`ui/` alongside `app/`.

## Environment variables

Copy `.env.example` to `.env`. Never commit `.env`.

| Variable | Default | Purpose |
|---|---|---|
| `APP_ENV` | `development` | Environment name |
| `LOG_LEVEL` | `INFO` | Structured JSON log level |
| `LOG_DIR` | `logs` | Directory for rotating JSON log files (`./logs:/app/logs` in Compose) |
| `LOG_TO_FILE` | `true` | Write rotating JSON log files alongside stdout |
| `LOG_MAX_BYTES` | `10485760` | Max size per log file before rotation (10 MiB) |
| `LOG_BACKUP_COUNT` | `5` | Number of rotated backup files retained |
| `DATABASE_URL` | placeholder in `.env.example` | PostgreSQL connection URL |
| `RABBITMQ_URL` | placeholder in `.env.example` | RabbitMQ AMQP connection URL |
| `RABBITMQ_MANAGEMENT_URL` | `http://localhost:15672` | Used by `/metrics` to refresh queue depth |
| `GROQ_API_KEY` | empty | Groq API key; required for the investigation agent |
| `GROQ_MODEL` | `llama-3.3-70b-versatile` | Groq model name |
| `GROQ_TIMEOUT_SECONDS` | `20` | Per-request LLM timeout |
| `GROQ_MAX_ATTEMPTS` | `3` | Bounded LLM retries |
| `QDRANT_URL` | `http://localhost:6333` | Qdrant endpoint |
| `QDRANT_API_KEY` | empty | Optional Qdrant API key |
| `QDRANT_COLLECTION` | `fraudguard_policies` | Policy collection name |
| `QDRANT_TIMEOUT_SECONDS` | `5` | Qdrant request timeout |
| `EMBEDDING_MODEL` | `sentence-transformers/all-MiniLM-L6-v2` | Embedding model |
| `MODEL_ARTIFACT_PATH` | `model/LightGBM_gridsearch_model.joblib` | Model artifact path |
| `MODEL_VERSION` | `1.0` | Stored prediction model version |
| `THRESHOLD_VERSION` | `v1` | Threshold YAML version to load |
| `JWT_SECRET` | placeholder in `.env.example` | HS256 signing secret — use a strong random secret (32+ bytes) in `.env` |
| `JWT_ALGORITHM` | `HS256` | JWT algorithm |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `60` | Token lifetime |
| `RATE_LIMIT_PER_MINUTE` | `120` | Per-client API rate limit |
| `MAX_REQUEST_BODY_BYTES` | `65536` | Maximum request body size |
| `MAX_DELIVERY_ATTEMPTS` | `3` | Worker retry attempts before DLQ |
| `RETRY_BACKOFF_MS` | `1000` | Base retry delay |
| `AGENT_MAX_STEPS` | `12` | Investigation graph node bound |
| `AGENT_TIMEOUT_SECONDS` | `60` | Investigation wall-clock budget |
| `AGENT_TOOL_TIMEOUT_SECONDS` | `5` | Per-tool timeout budget |
| `AGENT_HISTORY_LIMIT` | `25` | Customer history record bound |

Inside Docker Compose, service URLs are overridden to `postgres`, `rabbitmq`,
and `qdrant` hostnames.

## Authentication and roles

There is no user table; roles travel in signed JWTs. Mint local tokens with:

```bash
uv run python scripts/issue_token.py --subject demo_client --role api_client
uv run python scripts/issue_token.py --subject investigator_jane --role investigator
```

Roles:

| Role | Capabilities |
|---|---|
| `api_client` | Submit transactions and read transaction/prediction data |
| `admin` | Submit and read transactions; read cases and reports |
| `investigator` | Read transactions/cases/reports; record case reviews |
| `auditor` | Read transactions, cases, and reports (read-only) |
| `ml_engineer` | No access to the current API routes |

Missing or invalid bearer token returns `401`; a valid token without permission
returns `403`.

On bash:

```bash
export TOKEN=$(uv run python scripts/issue_token.py --subject demo_client --role api_client)
```

On Windows PowerShell:

```powershell
$TOKEN = (uv run python scripts/issue_token.py --subject demo_client --role api_client).Trim()
```

## API reference and examples

Interactive OpenAPI docs: `http://localhost:8000/docs`.

### Health and metrics (public)

| Method | Path | Description |
|---|---|---|
| `GET` | `/health` | Liveness: `{"status":"ok"}` |
| `GET` | `/ready` | Checks PostgreSQL, RabbitMQ, and Qdrant; `200` or `503` |
| `GET` | `/metrics` | Prometheus exposition text |

### Transactions

| Method | Path | Roles | Description |
|---|---|---|---|
| `POST` | `/api/v1/transactions` | `api_client`, `admin` | Persist and enqueue scoring |
| `GET` | `/api/v1/transactions/{id}` | `api_client`, `investigator`, `auditor`, `admin` | Read stored transaction |
| `GET` | `/api/v1/transactions/{id}/prediction` | same | Latest prediction (`404` until scored) |

Submit a transaction:

```bash
curl -X POST http://localhost:8000/api/v1/transactions \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "X-Correlation-ID: demo-corr-1" \
  -d '{
    "transaction_id": "txn_demo_1001",
    "customer_id": "customer_demo_101",
    "amount": 4500.00,
    "currency": "USD",
    "transaction_timestamp": "2026-12-24T08:00:00Z",
    "merchant_id": "merchant_demo_22",
    "merchant_category": "electronics",
    "payment_channel": "online",
    "country": "US",
    "device_id": "device_demo_77"
  }'
```

Responses:

- New transaction: `201 {"transaction_id":"txn_demo_1001","status":"accepted","message":"Transaction stored for fraud scoring"}`
- Identical duplicate: `200`, `status: "duplicate"`, no second row or job
- Same ID with different data: `409`
- Invalid payload or extra fields: `422`
- Broker unavailable after commit: `503`; retry the same submission to enqueue it

Read transaction and prediction:

```bash
curl http://localhost:8000/api/v1/transactions/txn_demo_1001 \
  -H "Authorization: Bearer $TOKEN"

curl http://localhost:8000/api/v1/transactions/txn_demo_1001/prediction \
  -H "Authorization: Bearer $TOKEN"
```

### Cases and human review

| Method | Path | Roles | Description |
|---|---|---|---|
| `GET` | `/api/v1/cases?status=&limit=&offset=` | `investigator`, `auditor`, `admin` | List cases newest first |
| `GET` | `/api/v1/cases/{case_id}` | `investigator`, `auditor`, `admin` | Read case details |
| `GET` | `/api/v1/cases/{case_id}/report` | `investigator`, `auditor`, `admin` | Read latest agent report |
| `POST` | `/api/v1/cases/{case_id}/review` | `investigator` only | Record final outcome |

Review request body:

- `outcome`: `confirmed_fraud`, `not_fraud`, or `inconclusive`
- `review_notes`: optional, maximum 2000 characters

Behavior:

- Only cases in `pending_human_review` can be reviewed; other statuses return `409`.
- A second review returns `409`.
- Success stores `assigned_reviewer_id`, `reviewed_at`, `review_notes`, and a
  `review_recorded` audit event.

```bash
# Mint an investigator token
export INVESTIGATOR_TOKEN=$(uv run python scripts/issue_token.py --subject investigator_jane --role investigator)

curl "http://localhost:8000/api/v1/cases?status=pending_human_review&limit=20&offset=0" \
  -H "Authorization: Bearer $INVESTIGATOR_TOKEN"

curl http://localhost:8000/api/v1/cases/<case_id> \
  -H "Authorization: Bearer $INVESTIGATOR_TOKEN"

curl http://localhost:8000/api/v1/cases/<case_id>/report \
  -H "Authorization: Bearer $INVESTIGATOR_TOKEN"

curl -X POST http://localhost:8000/api/v1/cases/<case_id>/review \
  -H "Authorization: Bearer $INVESTIGATOR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"outcome":"confirmed_fraud","review_notes":"Device reused across four accounts"}'
```

Case statuses: `pending_investigation`, `investigating`,
`pending_human_review`, `confirmed_fraud`, `not_fraud`, `inconclusive`, `error`.

## Full workflow walkthrough

1. Start infrastructure, apply migrations, and ingest policies (see
   [Run locally with uv](#run-locally-with-uv)).
2. Run API, scoring worker, and investigation worker.
3. Submit a transaction with an `api_client` token.
4. Watch the API logs and workers:
   - scoring worker persists a prediction and writes `prediction_scored`;
   - for the investigation band it creates a case and writes `case_created`;
   - investigation worker marks the case `investigating`, calls tools, searches
     Qdrant, calls Groq, stores a report, sets `pending_human_review`, and writes
     `report_created`.
5. Read `GET /api/v1/transactions/{id}/prediction`.
6. List cases with an investigator token and read the report.
7. Submit a review and check the case status is final.

Important demo note: the committed LightGBM artifact is trained on ULB PCA
features, while the ingestion API does not receive ULB `V1..V28`. The feature
adapter synthesizes those deterministically from transaction fields, so ordinary
synthetic transactions often score `0.0` and route to `normal`. To force the
investigation path for a local demo, temporarily edit
`policies/thresholds/v1.yaml`:

```yaml
low_max: 0.0
investigation_min: 0.0
```

Then restart the scoring worker and submit a transaction; a `0.0` score routes to
`investigation`. Revert the placeholder thresholds afterwards.

## Model, features, and thresholds

- Artifact: `model/LightGBM_gridsearch_model.joblib`
- Model name/version recorded: `LightGBM` / `MODEL_VERSION`
- Feature adapter: time-of-day seconds, raw amount, and deterministic synthetic
  `V1..V28` derived from SHA-256 of transaction identifiers and context
- Thresholds: `policies/thresholds/<THRESHOLD_VERSION>.yaml`
  - below `low_max`: `normal`
  - below `investigation_min`: `monitoring`
  - at or above `investigation_min`: `investigation`
- Default `v1.yaml` thresholds (`0.30`, `0.70`) are placeholders and unvalidated;
  recorded evaluation metrics live in `model/evaluation_results.csv`.
- **Standalone HTML predictor (`model/index.html`):** Open directly in any
  browser (no backend required) to test the LightGBM model with all 500 trees
  embedded, verified `joblib` parity presets, CSV/JSON batch scoring, metadata
  synthesis, optional live API polling, and benchmark diagnostics.

## Metrics and observability

### Structured file logging (`logs/`)

All services emit single-line JSON logs (including `correlation_id` when set)
to both `stdout` and rotating UTF-8 files inside `logs/`:

| Service / script | Log file |
|---|---|
| FastAPI (`app/main.py`) | `logs/api.log` |
| Scoring worker (`workers/scoring_worker.py`) | `logs/scoring_worker.log` |
| Investigation worker (`workers/investigation_worker.py`) | `logs/investigation_worker.log` |
| Model smoke script (`scripts/model_smoke.py`) | `logs/model_smoke.log` |
| All `ERROR` and above | `logs/error.log` (created lazily on first error) |

`logs/.gitkeep` is tracked in Git while `logs/*` is ignored via `.gitignore`.
Docker Compose mounts `./logs:/app/logs` on `api`, `scoring-worker`, and
`investigation-worker`.

### Prometheus metrics

`GET /metrics` exposes Prometheus metrics. Key series:

- `fraudguard_http_requests_total`, `fraudguard_http_request_errors_total`,
  `fraudguard_http_request_duration_seconds`
- `fraudguard_predictions_total{risk_band}`
- `fraudguard_worker_messages_total{queue,status}`,
  `fraudguard_worker_retries_total{queue}`, `fraudguard_worker_dlq_total{queue}`
- `fraudguard_rabbitmq_queue_depth{queue}` (refreshed from the RabbitMQ
  management API on scrape)
- `fraudguard_agent_runs_total`, `fraudguard_agent_run_duration_seconds`
- `fraudguard_tool_calls_total`, `fraudguard_tool_call_duration_seconds`
- `fraudguard_llm_requests_total`, `fraudguard_llm_request_duration_seconds`

Import `docker/grafana-dashboard.json` into Grafana and point it at a Prometheus
datasource scraping the API `/metrics`.

Queue topology:

- `fraudguard.jobs` exchange routes to `fraudguard.scoring` and
  `fraudguard.investigation`
- retry queues `fraudguard.<job>.retry.<attempt>` with TTL backoff
- dead-letter queues `fraudguard.<job>.dlq`

## Tests, lint, and scripts

Install full local dependencies first: `uv sync --extra ml --extra rag`.

```bash
uv run ruff check .
uv run pytest -q
uv run pytest -q -m "not ml"        # skip tests needing the ml extra
```

Scripts:

```bash
uv run python scripts/issue_token.py --subject demo_client --role api_client
uv run python scripts/model_smoke.py
uv run python scripts/seed_synthetic.py --transactions 25 --out data/synthetic
uv run python -m scripts.ingest_policies
uv run python -m scripts.ingest_policies --recreate-collection
uv run python scripts/load_test.py --count 100 --concurrency 10
```

Load test options: `--base-url`, `--count`, `--concurrency`, `--timeout`. It
mints an in-process `api_client` token using the local `JWT_SECRET` and reports
status counts plus avg/p50/p95/p99 latency.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `column investigation_cases.reviewed_at does not exist` | Run `uv run alembic upgrade head` (or rebuild/restart the API container, which migrates on start). |
| `/ready` reports a dependency `unavailable` | Check that Postgres, RabbitMQ, and Qdrant are running (`docker compose ps`) and that `.env` URLs match. |
| `GROQ_API_KEY is not configured` in investigation worker | Put a valid key in `.env`; without it investigations fail with an audited `error` case and retry/DLQ path. |
| Reports miss policy citations | Run `uv run python -m scripts.ingest_policies` (or the compose `policy-ingest` tool profile) and confirm Qdrant is reachable. |
| Transaction stays without prediction (`404` / *scoring pending*) | Confirm `logs/scoring_worker.log` exists and the worker is running (`uv run python -m workers.scoring_worker`); retry submission if the API returned `503`. |
| High-risk demo never creates a case | The synthetic feature bridge usually scores near `0.0`; temporarily lower thresholds as shown in the [walkthrough](#full-workflow-walkthrough). |
| `docker compose build` is very slow or disk-heavy | The image installs torch/Sentence Transformers via `--extra rag`; allow time or pre-build once and reuse the image. |
| `/metrics` queue depth stays zero | Check `RABBITMQ_MANAGEMENT_URL` and RabbitMQ management credentials; an unreachable management API fails softly without breaking `/metrics`. |
| PowerShell token command returns nothing | Use `(uv run python scripts/issue_token.py ...).Trim()` as shown above. |

## Known limitations

- Synthetic ULB feature bridge carries no real behavioral signal; thresholds are
  placeholders.
- Rate limiting is in-process memory only; multi-process deployments need
  gateway/shared-store limits.
- `POST /api/v1/transactions` uses commit-then-publish; a broker outage can leave
  a stored transaction unqueued until the submission is retried.
- No user store or refresh tokens; roles come from signed JWTs.
- Policy chunking is character-window based over markdown/text; PDFs are not
  parsed.
- Review notes are stored on the case; audit rows record outcome and note
  presence, not the note text.
- `docker compose up` end-to-end should be validated on your machine; automated
  tests cover config, metrics, and failure paths.


