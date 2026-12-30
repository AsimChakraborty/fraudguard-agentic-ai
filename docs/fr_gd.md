# FraudGuard — Complete Guide (How It Works & How to Run It)

FraudGuard is an agentic AI fraud detection and investigation platform. It
accepts card transaction events over a REST API, scores them with a trained
LightGBM model through an asynchronous RabbitMQ pipeline, opens investigation
cases for high-risk transactions, runs a bounded LangGraph agent that gathers
evidence and searches a Qdrant policy knowledge base, produces a structured
investigation report with citations, and lets a human investigator record the
final outcome with a full audit trail.

> **Synthetic data only.** Do not use real customer, card, or payment data.

---

## Table of Contents

1. [What you get](#1-what-you-get)
2. [How it works](#2-how-it-works)
3. [Architecture and flowcharts](#3-architecture-and-flowcharts)
4. [Project structure](#4-project-structure)
5. [Prerequisites](#5-prerequisites)
6. [Quick start with Docker Compose (recommended)](#6-quick-start-with-docker-compose-recommended)
7. [Run locally with uv (alternative)](#7-run-locally-with-uv-alternative)
8. [First-to-last demo walkthrough](#8-first-to-last-demo-walkthrough)
9. [Browser console (PWA)](#9-browser-console-pwa)
10. [Authentication and roles](#10-authentication-and-roles)
11. [API reference](#11-api-reference)
12. [Case statuses and audit trail](#12-case-statuses-and-audit-trail)
13. [Model, features, and thresholds](#13-model-features-and-thresholds)
14. [Environment variables](#14-environment-variables)
15. [Metrics and observability](#15-metrics-and-observability)
16. [Tests, lint, and scripts](#16-tests-lint-and-scripts)
17. [Troubleshooting](#17-troubleshooting)
18. [Known limitations](#18-known-limitations)
19. [Related documents](#19-related-documents)

---

## 1. What you get

| Capability | Where it lives |
|---|---|
| Transaction intake API with validation, deduplication, RBAC, rate limits, audit logging | `app/` (FastAPI) |
| Asynchronous scoring worker using the LightGBM artifact + versioned thresholds | `workers/scoring_worker.py` |
| Risk routing to `normal`, `monitoring`, or `investigation`; case creation for investigation band | `app/services/scoring.py`, `workers/scoring_worker.py` |
| Investigation agent (LangGraph) with tools for transaction data, customer history, aggregates, behavior, policy search, and report writing | `agents/` |
| Policy knowledge base on Qdrant with local embeddings | `rag/`, `policies/` |
| Human review API (investigator-only decisions) | `app/api/routes/cases.py` |
| Immutable audit events for every significant action | `app/services/audit_service.py` |
| Prometheus metrics and a Grafana dashboard | `app/core/metrics.py`, `docker/grafana-dashboard.json` |
| Installable browser console (PWA, vanilla HTML/CSS/JS) | `ui/` |
| Docker Compose stack (PostgreSQL, RabbitMQ, Qdrant, API, workers) | `docker-compose.yml`, `docker/Dockerfile` |

---

## 2. How it works

FraudGuard is made of five moving parts:

1. **FastAPI API** (`app/`) — receives transactions, stores them in PostgreSQL,
   publishes a scoring job to RabbitMQ, and exposes read endpoints for cases and
   reports plus the investigator review endpoint. It also serves the PWA at
   `/ui/` and metrics at `/metrics`.
2. **RabbitMQ** — carries jobs with durable queues, retry queues with exponential
   backoff, and dead-letter queues (DLQ).
3. **Scoring worker** (`workers/scoring_worker.py`) — consumes scoring jobs,
   runs the LightGBM model, applies thresholds, stores a prediction, and creates
   an investigation case if the risk band is `investigation`.
4. **Investigation worker** (`workers/investigation_worker.py`) — consumes
   investigation jobs, runs the LangGraph agent, calls tools, searches Qdrant,
   asks the Groq LLM for structured analysis, validates and stores the report,
   and moves the case to `pending_human_review`.
5. **PostgreSQL + Qdrant + Groq** — PostgreSQL stores transactions,
   predictions, cases, reports, agent checkpoints, and audit events; Qdrant
   stores embedded policy chunks; Groq provides the LLM analysis step
   (`GROQ_API_KEY` is required for live investigation runs).

### The pipeline in one line

```
Transaction API -> PostgreSQL + RabbitMQ -> Scoring worker (LightGBM)
  -> investigation band? -> Case + RabbitMQ -> Investigation worker (LangGraph + Qdrant + Groq)
  -> Report stored -> Investigator reviews -> Final outcome + audit event
```

### Key design rules

- **Everything is asynchronous after intake.** `POST /api/v1/transactions`
  stores the transaction and publishes a job; it does not score inline.
- **Roles come from signed JWTs.** There is no user table. Mint local tokens
  with `scripts/issue_token.py`.
- **Investigation is bounded.** The agent has step, wall-clock, and per-tool
  timeouts (`AGENT_MAX_STEPS`, `AGENT_TIMEOUT_SECONDS`,
  `AGENT_TOOL_TIMEOUT_SECONDS`).
- **Every action is audited.** See [Case statuses and audit trail](#12-case-statuses-and-audit-trail).
- **Reports must validate.** The LLM output is validated against a strict
  report schema before it is stored; invalid output goes through the bounded
  retry/DLQ path.
- **Failure paths are explicit.** Broker outages, worker errors, retries, DLQ
  moves, and scoring failures are recorded in audit events and metrics.

---

## 3. Architecture and flowcharts

### 3.1 System architecture

```mermaid
flowchart LR
    subgraph Client["Client side"]
        APIUSER["API client / curl / load test"]
        BROWSER["Browser console (PWA at /ui/)"]
        INVEST["Investigator"]
    end

    subgraph App["Application (FastAPI)"]
        API["FraudGuard API<br/>JWT auth · rate limits · audit · metrics"]
        UI["Static PWA files (ui/)"]
    end

    subgraph Data["Data stores"]
        PG[("PostgreSQL<br/>transactions · predictions<br/>cases · reports · checkpoints · audits")]
        RMQ[["RabbitMQ<br/>scoring · investigation<br/>retry · DLQ"]]
        QD[("Qdrant<br/>policy knowledge base")]
    end

    subgraph Workers["Background workers"]
        SW["Scoring worker<br/>LightGBM + thresholds"]
        IW["Investigation worker<br/>LangGraph agent"]
    end

    GROQ["Groq LLM API"]
    PROM["Prometheus / Grafana"]

    APIUSER -->|"REST + Bearer JWT"| API
    BROWSER -->|"REST + Bearer JWT"| API
    INVEST -->|"REST + Bearer JWT"| API
    API --- UI

    API --> PG
    API -->|"publish scoring job"| RMQ
    API -->|"publish investigation job"| RMQ
    API -->|"/metrics"| PROM

    RMQ -->|"fraudguard.scoring"| SW
    RMQ -->|"fraudguard.investigation"| IW

    SW --> PG
    SW -->|"case_created + investigation job"| RMQ
    SW -->|"queue depth (mgmt API)"| RMQ

    IW --> PG
    IW -->|"policy search"| QD
    IW -->|"structured analysis"| GROQ
    IW -->|"metrics"| PROM
```

### 3.2 End-to-end request lifecycle

```mermaid
flowchart TD
    A["POST /api/v1/transactions<br/>(api_client or admin JWT)"] --> B{"Payload valid<br/>and new?"}
    B -- "invalid / extra fields" --> B1["422 Validation error"]
    B -- "same ID, different data" --> B2["409 Conflict"]
    B -- "identical duplicate" --> B3["200 duplicate<br/>no new row or job"]
    B -- "new" --> C["Store transaction in PostgreSQL<br/>audit: transaction_received"]
    C --> D{"Publish scoring job<br/>to RabbitMQ"}
    D -- "broker unavailable" --> D1["503 Service unavailable<br/>retry the same submission"]
    D -- "queued" --> E["201 accepted"]

    E --> F["Scoring worker consumes job"]
    F --> G{"Scoring succeeds?"}
    G -- "no (transient)" --> G1["Retry queue with backoff<br/>audit: scoring_failed<br/>then DLQ after max attempts"]
    G -- "yes" --> H["Run LightGBM model<br/>apply thresholds/v1.yaml"]
    H --> I["Store prediction<br/>audit: prediction_scored"]
    I --> J{"Risk band?"}
    J -- "normal / monitoring" --> J1["Done: no case created"]
    J -- "investigation" --> K["Create case: pending_investigation<br/>audit: case_created"]
    K --> L["Publish investigation job"]
    L --> M["Investigation worker consumes job"]
    M --> N["Case -> investigating"]
    N --> O["LangGraph agent: gather evidence,<br/>tool calls (audited), search Qdrant policies,<br/>call Groq LLM"]
    O --> P{"Run succeeds and<br/>report validates?"}
    P -- "no" --> P1["Audit failure event<br/>retry with backoff -> DLQ<br/>case -> error after final failure"]
    P -- "yes" --> Q["Store report + report_created audit<br/>case -> pending_human_review"]
    Q --> R["Investigator reads case/report<br/>GET /api/v1/cases/{id} and /report"]
    R --> S{"POST .../review<br/>(investigator only)"}
    S -- "not pending_human_review<br/>or already reviewed" --> S1["409 Conflict"]
    S -- "valid outcome + notes" --> T["Store reviewer, reviewed_at, notes<br/>audit: review_recorded<br/>case -> confirmed_fraud / not_fraud / inconclusive"]
```

### 3.3 Case state machine

```mermaid
stateDiagram-v2
    [*] --> pending_investigation: scoring routes to investigation
    pending_investigation --> investigating: investigation worker starts
    investigating --> pending_human_review: report stored
    investigating --> error: final failure / exhausted retries
    pending_human_review --> confirmed_fraud: investigator review
    pending_human_review --> not_fraud: investigator review
    pending_human_review --> inconclusive: investigator review
    pending_human_review --> pending_human_review: second review rejected (409)
    confirmed_fraud --> [*]
    not_fraud --> [*]
    inconclusive --> [*]
    error --> [*]
```

### 3.4 Quick-start decision flow

```mermaid
flowchart LR
    START["Start here"] --> Q1{"Docker Desktop<br/>available?"}
    Q1 -- "yes" --> D1["Copy .env.example -> .env<br/>add GROQ_API_KEY + JWT_SECRET"]
    D1 --> D2["docker compose up --build -d"]
    D2 --> D3["docker compose --profile tools run --rm policy-ingest"]
    D3 --> D4["Mint token, submit transaction<br/>open http://localhost:8000/ui/"]
    Q1 -- "no / want hot reload" --> L1["uv sync --extra ml --extra rag"]
    L1 --> L2["docker compose up -d postgres rabbitmq qdrant"]
    L2 --> L3["uv run alembic upgrade head<br/>uv run python -m scripts.ingest_policies"]
    L3 --> L4["Start uvicorn + scoring worker +<br/>investigation worker in 3 terminals"]
    L4 --> D4
```

---

## 4. Project structure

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
  embeddings.py       Sentence Transformer embedder
  ingestion.py        idempotent Qdrant ingestion
  retrieval.py        Qdrant policy retriever
workers/
  scoring_worker.py   scores transactions and routes risk bands
  investigation_worker.py runs the investigation agent
alembic/              database migrations (0001, 0002, 0003)
policies/
  sample_policies/    synthetic policy documents for RAG
  thresholds/v1.yaml  placeholder risk-routing thresholds
model/                trained LightGBM artifact, evaluation CSV, standalone HTML tester (`index.html`)
logs/                 rotating JSON runtime logs (`api.log`, `scoring_worker.log`, `investigation_worker.log`, `error.log`; `.gitkeep` tracked)
ui/                   installable PWA console (vanilla HTML/CSS/JS)
scripts/              token minting, seeding, model smoke, policy ingest, load test
docker/               Dockerfile and Grafana dashboard
docker-compose.yml    Postgres + RabbitMQ + Qdrant + API + workers
docs/                 phase-by-phase implementation notes (this guide included)
tests/                unit, integration, and evaluation tests
```

---

## 5. Prerequisites

| Tool | Needed for | Check |
|---|---|---|
| Docker Desktop (with Compose v2) | Recommended full-stack run | `docker compose version` |
| Python 3.12 + [uv](https://docs.astral.sh/uv/) | Local run, scripts, tests, token minting | `uv --version` |
| `curl` | API examples (PowerShell has `curl.exe`; `Invoke-RestMethod` also works) | `curl --version` |
| Groq API key | Live investigation agent runs (scoring/API work without it) | `GROQ_API_KEY` in `.env` |

Ports used on your machine: `8000` (API/UI), `5432` (PostgreSQL), `5672` and
`15672` (RabbitMQ AMQP and management UI), `6333` and `6334` (Qdrant).

---

## 6. Quick start with Docker Compose (recommended)

This starts everything in containers and is the fastest first-to-last path.

### Step 1 — Create `.env`

```bash
cp .env.example .env
```

Windows PowerShell:

```powershell
Copy-Item .env.example .env
```

Edit `.env` and set:

- `GROQ_API_KEY=<your Groq key>` — required for the investigation agent.
- `JWT_SECRET=<a strong random string of at least 32 bytes>` — replace the
  placeholder.

All URLs in `.env.example` already point at `localhost`; Compose overrides them
to the `postgres`, `rabbitmq`, and `qdrant` service hostnames automatically.

### Step 2 — Build and start the stack

```bash
docker compose up --build -d
```

The API container applies Alembic migrations on start
(`alembic upgrade head && uvicorn ...`). The first build can take a while
because the image installs the `ml` and `rag` extras (LightGBM, torch,
Sentence Transformers).

Check that everything is healthy:

```bash
docker compose ps
curl http://localhost:8000/health
curl http://localhost:8000/ready
```

`/ready` returns `200` with all checks `ok` when PostgreSQL, RabbitMQ, and
Qdrant are reachable; otherwise `503` with the failing dependency named.

### Step 3 — Ingest sample policies into Qdrant (once)

```bash
docker compose --profile tools run --rm policy-ingest
```

Re-running is idempotent. Use `--recreate-collection` only when you want a clean
collection.

### Step 4 — Open the browser console

Open `http://localhost:8000/ui/` (the root `/` redirects there). Mint a token
in another terminal (see [Step 5](#step-5--mint-tokens-and-run-the-demo)) and
paste it into the access screen. See [Browser console (PWA)](#9-browser-console-pwa).

### Step 5 — Mint tokens and run the demo

Mint tokens (tokens are valid for 60 minutes by default):

```bash
uv run python scripts/issue_token.py --subject demo_client --role api_client
uv run python scripts/issue_token.py --subject investigator_jane --role investigator
```

On Windows PowerShell, capture the token in a variable (the call prints a
trailing newline):

```powershell
$TOKEN = (uv run python scripts/issue_token.py --subject demo_client --role api_client).Trim()
```

Follow [First-to-last demo walkthrough](#8-first-to-last-demo-walkthrough) to
submit a transaction, watch it get scored, read the investigation report, and
record a review.

### Service URLs

| Service | URL / port |
|---|---|
| API (and OpenAPI docs at `/docs`) | `http://localhost:8000` |
| Browser console (PWA) | `http://localhost:8000/ui/` |
| Prometheus metrics | `http://localhost:8000/metrics` |
| PostgreSQL | `localhost:5432` (`fraudguard` / `fraudguard`) |
| RabbitMQ AMQP | `localhost:5672` (`fraudguard` / `fraudguard`) |
| RabbitMQ management UI | `http://localhost:15672` (`fraudguard` / `fraudguard`) |
| Qdrant | `http://localhost:6333` (dashboard at `/dashboard`) |

### Stop the stack

```bash
docker compose down        # keep data volumes
docker compose down -v     # also remove Postgres/RabbitMQ/Qdrant data
```

---

## 7. Run locally with uv (alternative)

Use this when you want hot reload and direct Python processes while
dependencies run in containers.

### Step 1 — Install dependencies

```bash
uv sync --extra ml --extra rag
```

`uv sync` alone is enough for API-only work; `--extra ml` is needed to run the
model, scoring worker, and ML tests; `--extra rag` is needed to ingest and embed
policies.

### Step 2 — Prepare `.env`

```bash
cp .env.example .env
```

Set `GROQ_API_KEY` and a strong `JWT_SECRET` as above. The default URLs assume
services on `localhost`.

### Step 3 — Start infrastructure only

```bash
docker compose up -d postgres rabbitmq qdrant
```

Skip this if you already run these services natively; match the URLs in `.env`.

### Step 4 — Apply migrations and ingest policies

```bash
uv run alembic upgrade head
uv run python -m scripts.ingest_policies
```

### Step 5 — Start the API

```bash
uv run uvicorn app.main:app --reload --port 8000
```

### Step 6 — Start both workers in two more terminals

Terminal 2:

```bash
uv run python -m workers.scoring_worker
```

Terminal 3:

```bash
uv run python -m workers.investigation_worker
```

Terminals 4+: mint tokens and call the API / open
`http://localhost:8000/ui/`.

---

## 8. First-to-last demo walkthrough

Prerequisites: the stack is running, migrations are applied, and policies are
ingested.

### Bash (Linux, macOS, WSL, Git Bash)

```bash
# 1. Mint tokens
export TOKEN=$(uv run python scripts/issue_token.py --subject demo_client --role api_client)
export INVESTIGATOR_TOKEN=$(uv run python scripts/issue_token.py --subject investigator_jane --role investigator)

# 2. Submit a transaction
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

# 3. Wait a second, then read the prediction
curl http://localhost:8000/api/v1/transactions/txn_demo_1001 \
  -H "Authorization: Bearer $TOKEN"
curl http://localhost:8000/api/v1/transactions/txn_demo_1001/prediction \
  -H "Authorization: Bearer $TOKEN"

# 4. List cases awaiting human review
curl "http://localhost:8000/api/v1/cases?status=pending_human_review&limit=20&offset=0" \
  -H "Authorization: Bearer $INVESTIGATOR_TOKEN"

# 5. Read the case and its latest report (replace <case_id>)
curl http://localhost:8000/api/v1/cases/<case_id> \
  -H "Authorization: Bearer $INVESTIGATOR_TOKEN"
curl http://localhost:8000/api/v1/cases/<case_id>/report \
  -H "Authorization: Bearer $INVESTIGATOR_TOKEN"

# 6. Record the human review decision
curl -X POST http://localhost:8000/api/v1/cases/<case_id>/review \
  -H "Authorization: Bearer $INVESTIGATOR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"outcome":"confirmed_fraud","review_notes":"Device reused across four accounts"}'

# 7. Confirm the case is now in a final status
curl http://localhost:8000/api/v1/cases/<case_id> \
  -H "Authorization: Bearer $INVESTIGATOR_TOKEN"
```

### Windows PowerShell

```powershell
# 1. Mint tokens
$TOKEN = (uv run python scripts/issue_token.py --subject demo_client --role api_client).Trim()
$INVESTIGATOR_TOKEN = (uv run python scripts/issue_token.py --subject investigator_jane --role investigator).Trim()

# 2. Submit a transaction
$body = @'
{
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
}
'@
Invoke-RestMethod -Method Post -Uri http://localhost:8000/api/v1/transactions `
  -Headers @{ Authorization = "Bearer $TOKEN"; "X-Correlation-ID" = "demo-corr-1" } `
  -ContentType "application/json" -Body $body

# 3. Read the transaction and prediction
Invoke-RestMethod http://localhost:8000/api/v1/transactions/txn_demo_1001 -Headers @{ Authorization = "Bearer $TOKEN" }
Invoke-RestMethod http://localhost:8000/api/v1/transactions/txn_demo_1001/prediction -Headers @{ Authorization = "Bearer $TOKEN" }

# 4. List cases pending human review
Invoke-RestMethod "http://localhost:8000/api/v1/cases?status=pending_human_review&limit=20&offset=0" -Headers @{ Authorization = "Bearer $INVESTIGATOR_TOKEN" }

# 5. Read case + report (replace <case_id>)
Invoke-RestMethod http://localhost:8000/api/v1/cases/<case_id> -Headers @{ Authorization = "Bearer $INVESTIGATOR_TOKEN" }
Invoke-RestMethod http://localhost:8000/api/v1/cases/<case_id>/report -Headers @{ Authorization = "Bearer $INVESTIGATOR_TOKEN" }

# 6. Record review
$review = '{"outcome":"confirmed_fraud","review_notes":"Device reused across four accounts"}'
Invoke-RestMethod -Method Post -Uri http://localhost:8000/api/v1/cases/<case_id>/review `
  -Headers @{ Authorization = "Bearer $INVESTIGATOR_TOKEN" } `
  -ContentType "application/json" -Body $review
```

### What each response means

| Step | Expected result |
|---|---|
| Submit new transaction | `201 {"transaction_id":"txn_demo_1001","status":"accepted","message":"Transaction stored for fraud scoring"}` |
| Submit the exact same transaction again | `200`, `status: "duplicate"`, no second row or job |
| Reuse the ID with different data | `409` |
| Invalid payload / extra fields | `422` |
| Broker unavailable after commit | `503`; retry the same submission to enqueue it |
| `GET .../prediction` before the worker runs | `404`; retry shortly |
| List cases | `{items, total, limit, offset}`; cases newest first |
| Read report before investigation finishes | `404` (or case not yet `pending_human_review`) |
| Review with non-investigator token | `403` |
| Review a case not in `pending_human_review`, or review twice | `409` |

### Demo tip — force the investigation path

The committed LightGBM artifact is trained on ULB PCA features (`V1..V28`),
which the ingestion API does not receive. The feature adapter synthesizes them
deterministically from transaction fields, so ordinary synthetic transactions
often score `0.0` and route to `normal` (no case is created). To force the full
investigation flow in a local demo, temporarily edit
`policies/thresholds/v1.yaml`:

```yaml
low_max: 0.0
investigation_min: 0.0
```

Restart the scoring worker (or rebuild the container) and submit a transaction:
a `0.0` score now routes to `investigation`, creating a case that goes through
the investigation worker to `pending_human_review`. Revert the thresholds
afterwards.

With Docker Compose, the threshold file lives inside the built image, so after
editing `policies/thresholds/v1.yaml` locally rebuild the scoring worker:

```bash
docker compose up --build -d scoring-worker
```

With a local uv run, the worker reads the file directly — just restart the
scoring worker process.

---

## 9. Browser console (PWA)

The API serves an installable, framework-free web console from `ui/` at
`http://localhost:8000/ui/` (root `/` redirects there; the Docker image copies
`ui/`).

1. Mint a token for the role you want to exercise:

   ```bash
   uv run python scripts/issue_token.py --subject demo_client --role api_client
   uv run python scripts/issue_token.py --subject investigator_jane --role investigator
   ```

2. Open `http://localhost:8000/ui/`, paste the token, and enter the console.
   The token is stored in browser local storage, decoded client-side for
   subject/role/expiry, and sent only to this API.

| Role | Views in the console |
|---|---|
| `api_client` | Submit transaction (polls for the prediction), transaction lookup |
| `investigator` | Case ledger, case dossier/report, review form, transaction lookup |
| `auditor` | Case ledger and dossiers (read-only), transaction lookup |
| `admin` | Submit transaction, case ledger, transaction lookup |

The service worker caches the static shell only; API, `/health`, `/ready`, and
`/metrics` calls always go to the network. Live API calls pause while the
browser is offline. Server-side RBAC is always enforced regardless of what the
UI shows (for example, review is investigator-only).

Files: `ui/index.html`, `ui/styles.css`, `ui/app.js`,
`ui/manifest.webmanifest`, `ui/sw.js` (cache `fraudguard-ui-v2`), `ui/icons/icon.svg`.
The console includes a sticky topbar with status dots, tabular numerals for KPIs/ledgers, and print styles for investigation dossiers.

---

## 10. Authentication and roles

There is no user table; roles travel in signed JWTs. Mint local tokens with:

```bash
uv run python scripts/issue_token.py --subject demo_client --role api_client
uv run python scripts/issue_token.py --subject investigator_jane --role investigator
```

Options: `--subject` (default `demo_user`), `--role` (default `api_client`),
`--minutes` (defaults to `ACCESS_TOKEN_EXPIRE_MINUTES`, 60).

| Role | Capabilities |
|---|---|
| `api_client` | Submit transactions; read transaction and prediction data |
| `admin` | Submit and read transactions; read cases and reports |
| `investigator` | Read transactions/cases/reports; **record case reviews** |
| `auditor` | Read transactions, cases, and reports (read-only) |
| `ml_engineer` | No access to the current API routes |

Missing or invalid bearer token returns `401`; a valid token without permission
returns `403`.

Mint tokens with the same `JWT_SECRET` the API and workers use (from `.env`).
If you run the API and scripts from the same directory and `.env`, they match
automatically.

---

## 11. API reference

Interactive OpenAPI docs: `http://localhost:8000/docs`.

### Public endpoints

| Method | Path | Description |
|---|---|---|
| `GET` | `/` | Redirects to `/ui/` |
| `GET` | `/ui/` | Browser console (PWA) |
| `GET` | `/health` | Liveness: `{"status":"ok"}` |
| `GET` | `/ready` | Checks PostgreSQL, RabbitMQ, Qdrant; `200` or `503` |
| `GET` | `/metrics` | Prometheus exposition text |

### Transactions

| Method | Path | Roles | Description |
|---|---|---|---|
| `POST` | `/api/v1/transactions` | `api_client`, `admin` | Persist and enqueue scoring |
| `GET` | `/api/v1/transactions/{id}` | `api_client`, `investigator`, `auditor`, `admin` | Read stored transaction |
| `GET` | `/api/v1/transactions/{id}/prediction` | same | Latest prediction (`404` until scored) |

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

The report body includes the model name/version/score, model outputs, observed
facts, findings, hypotheses, policy references (document ID, section, page),
limitations, missing evidence, recommendation, and status.

---

## 12. Case statuses and audit trail

### Case statuses

| Status | Meaning |
|---|---|
| `pending_investigation` | Case created by the scoring worker; awaiting the investigation worker |
| `investigating` | Investigation worker is running the agent |
| `pending_human_review` | Report stored; waiting for an investigator decision |
| `confirmed_fraud` | Investigator-final outcome |
| `not_fraud` | Investigator-final outcome |
| `inconclusive` | Investigator-final outcome |
| `error` | Investigation failed after retries/DLQ or other terminal failure |

### Audit events

Audit rows record what happened, who did it, and correlation metadata. Secrets,
tokens, and full review-note text are never stored in audit rows (review audit
rows record outcome and whether notes were present).

| Event | Written when |
|---|---|
| `transaction_received` | A new transaction is accepted at intake |
| `prediction_scored` | The scoring worker stores a prediction |
| `case_created` | Scoring routes a transaction to investigation and creates a case |
| `scoring_failed` | A scoring attempt fails, is retried, or is dead-lettered |
| `agent_tool_call` | The investigation agent invokes a tool (tool name, status, timing, retrieved policy IDs) |
| `report_created` | A validated investigation report is stored |
| `investigation_retry_scheduled` | An investigation attempt fails and is scheduled for retry |
| `review_recorded` | An investigator records a final review outcome |

---

## 13. Model, features, and thresholds

- **Artifact:** `model/LightGBM_gridsearch_model.joblib`
- **Recorded model name/version:** `LightGBM` / `MODEL_VERSION` (default `1.0`)
- **Feature adapter:** time-of-day seconds, raw amount, and deterministic
  synthetic `V1..V28` derived from SHA-256 of transaction identifiers/context
- **Thresholds file:** `policies/thresholds/<THRESHOLD_VERSION>.yaml`
  - score below `low_max` → `normal`
  - score below `investigation_min` → `monitoring`
  - score at or above `investigation_min` → `investigation`
- **Default `v1.yaml`:** `low_max: 0.30`, `investigation_min: 0.70` — placeholders,
  not validated; evaluation metrics live in `model/evaluation_results.csv`.
- **Standalone HTML predictor:** `model/index.html` embeds all 500 LightGBM trees directly in the browser (zero backend required) with verified `joblib` parity presets, CSV/JSON batch scoring, metadata synthesis, optional live API polling, and diagnostics from `model/evaluation_results.csv`.

Only the `investigation` band creates a case and triggers the investigation
agent. `monitoring` and `normal` are stored as predictions only.

---

## 14. Environment variables

Copy `.env.example` to `.env`. Never commit `.env`.

| Variable | Default | Purpose |
|---|---|---|
| `APP_ENV` | `development` | Environment name |
| `LOG_LEVEL` | `INFO` | Structured JSON log level |
| `LOG_DIR` | `logs` | Directory for rotating JSON log files (mounted via `./logs:/app/logs` in Compose) |
| `LOG_TO_FILE` | `true` | Write rotating JSON log files alongside stdout |
| `LOG_MAX_BYTES` | `10485760` | Max size per log file before rotation (10 MiB) |
| `LOG_BACKUP_COUNT` | `5` | Number of rotated backup files retained |
| `DATABASE_URL` | `postgresql+psycopg://fraudguard:fraudguard@localhost:5432/fraudguard` | PostgreSQL connection |
| `RABBITMQ_URL` | `amqp://fraudguard:fraudguard@localhost:5672/` | AMQP connection |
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
| `JWT_SECRET` | placeholder | HS256 signing secret; replace in every real environment |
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

Inside Docker Compose, `DATABASE_URL`, `RABBITMQ_URL`,
`RABBITMQ_MANAGEMENT_URL`, and `QDRANT_URL` are overridden to the `postgres`,
`rabbitmq`, and `qdrant` service hostnames.

---

## 15. Metrics and observability

### Structured file logging (`logs/`)

All services emit single-line JSON logs (with `correlation_id` when present) to both `stdout` and rotating UTF-8 files under `logs/`:

- `logs/api.log` — FastAPI request/service logs (`app/main.py`)
- `logs/scoring_worker.log` — Scoring worker logs (`workers/scoring_worker.py`)
- `logs/investigation_worker.log` — Investigation worker logs (`workers/investigation_worker.py`)
- `logs/model_smoke.log` — Model smoke script logs (`scripts/model_smoke.py`)
- `logs/error.log` — `ERROR` and above across services (created lazily via `delay=True`)

`logs/.gitkeep` is tracked in Git while `logs/*` is ignored via `.gitignore`. Docker Compose mounts `./logs:/app/logs` on the API and both workers so logs persist on the host.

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

Import `docker/grafana-dashboard.json` into Grafana and point it at a
Prometheus datasource scraping the API `/metrics`.

Queue topology:

- `fraudguard.jobs` exchange routes to `fraudguard.scoring` and
  `fraudguard.investigation`
- retry queues `fraudguard.<job>.retry.<attempt>` with TTL backoff
- dead-letter queues `fraudguard.<job>.dlq`

---

## 16. Tests, lint, and scripts

Install full local dependencies first: `uv sync --extra ml --extra rag`.

```bash
uv run ruff check .
uv run pytest -q                    # full suite (236 tests expected)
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

---

## 17. Troubleshooting

| Symptom | Fix |
|---|---|
| `column investigation_cases.reviewed_at does not exist` | Run `uv run alembic upgrade head` (or rebuild/restart the API container, which migrates on start). |
| `/ready` reports a dependency `unavailable` | Check that PostgreSQL, RabbitMQ, and Qdrant are running (`docker compose ps`) and that `.env` URLs match. |
| `GROQ_API_KEY is not configured` in investigation worker | Put a valid key in `.env`; without it investigations fail with an audited `error` case and retry/DLQ path. |
| Reports miss policy citations | Run `uv run python -m scripts.ingest_policies` (or the Compose `policy-ingest` tool profile) and confirm Qdrant is reachable. |
| Transaction stays without prediction | Ensure the scoring worker is running and RabbitMQ is reachable; retry submission if the API returned `503`. |
| High-risk demo never creates a case | Synthetic scores are often `0.0`; temporarily set `low_max: 0.0` and `investigation_min: 0.0` in `policies/thresholds/v1.yaml` and restart the scoring worker. Revert afterwards. |
| `docker compose build` is slow or disk-heavy | The image installs torch/Sentence Transformers via `--extra rag`; allow time or pre-build once and reuse the image. |
| `/metrics` queue depth stays zero | Check `RABBITMQ_MANAGEMENT_URL` and RabbitMQ management credentials; an unreachable management API fails softly without breaking `/metrics`. |
| PowerShell token command returns nothing/odd output | Capture it as `(uv run python scripts/issue_token.py ...).Trim()`. |
| Token returns `401` after an hour | Tokens expire after `ACCESS_TOKEN_EXPIRE_MINUTES`; mint a fresh one. |
| Review returns `403` | Only the `investigator` role can call `POST /api/v1/cases/{id}/review`. |

---

## 18. Known limitations

- Synthetic ULB feature bridge carries no real behavioral signal; thresholds are
  placeholders.
- Rate limiting is in-process memory only; multi-process deployments need
  gateway/shared-store limits.
- `POST /api/v1/transactions` uses commit-then-publish; a broker outage can
  leave a stored transaction unqueued until the submission is retried.
- No user store or refresh tokens; roles come from signed JWTs.
- Policy chunking is character-window based over markdown/text; PDFs are not
  parsed.
- Review notes are stored on the case; audit rows record outcome and note
  presence, not the note text.
- `docker compose up` end-to-end should be validated on your machine; automated
  tests cover config, metrics, UI serving, and failure paths.

---

## 19. Related documents

| Document | Contents |
|---|---|
| `README.md` | Project overview and quick reference |
| `docs/phase-1-model-integration.md` | Model and feature adapter |
| `docs/phase-2-ingestion-api.md` | Persistence, API, RBAC |
| `docs/phase-3-scoring-worker.md` | RabbitMQ and scoring worker |
| `docs/phase-4-investigation-agent.md` | LangGraph agent and report flow |
| `docs/phase-5-rag-qdrant.md` | Qdrant policy knowledge base |
| `docs/phase-6-human-review-audit.md` | Human review and audit logging |
| `docs/phase-7-deployment-observability.md` | Docker Compose, metrics, dashboard |
| `doc/spec.md` | Product and technical specification |
| `doc/implementation-plan.md` | Phase-by-phase delivery plan |
