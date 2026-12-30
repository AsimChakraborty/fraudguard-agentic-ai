# Phase 2 — Persistence, Ingestion API & RBAC

Status: complete (gate passed)
Date: December 24, 2026
Related plan: `doc/implementation-plan.md` § Phase 2
Guidelines: `doc/DEVELOPMENT_GUIDELINES.md`

## Goal

Validate and persist FR-01 transactions with idempotent duplicate handling,
role-protected API access, and a schema/migration baseline ready for the
Qdrant-backed policy knowledge base.

## What was built

| File | Responsibility |
|---|---|
| `app/db/base.py` | Shared SQLAlchemy `DeclarativeBase`. |
| `app/db/models.py` | ORM models for all spec §12 tables: `transactions`, `predictions`, `investigation_cases`, `investigation_reports`, `audit_events` with FKs, unique constraints, indexes, timezone timestamps, JSON/JSONB metadata, portable CHECK-backed enums. |
| `app/db/session.py` | Process-wide engine/session factory, `get_db` dependency, `reset_database_state()`, `check_database_connection()` (`SELECT 1`). |
| `alembic.ini`, `alembic/env.py`, `alembic/versions/0001_initial_schema.py` | Initial migration; enables `CREATE EXTENSION IF NOT EXISTS vector` on PostgreSQL and creates all tables/indexes/constraints. Downgrade drops tables in reverse order. |
| `app/core/enums.py` | `Role`, `CaseStatus` (all FR-07 statuses), `PredictionStatus`. |
| `app/core/security.py` | JWT access token creation/validation (`sub`, `role`, `iat`, `exp`, `type`), `Principal`, `AuthError`. |
| `app/core/middleware.py` | `RequestSizeLimitMiddleware` (413) and per-client `RateLimitMiddleware` (429, `/health` + `/ready` exempt). |
| `app/api/dependencies.py` | Bearer auth dependency (`401`) and `require_roles(...)` RBAC dependency (`403`), `DbSession` alias. |
| `app/schemas/transaction.py` | `TransactionCreate` (extra fields forbidden, field constraints, UTC timestamp normalization), `TransactionRead`, `TransactionSubmitResponse`, `PredictionRead`. |
| `app/schemas/report.py` | Structured report schema for FR-04 / spec §11.3 (findings require evidence). |
| `app/services/transaction_service.py` | `submit_transaction` (idempotent create / dedup / conflict), `get_transaction`, `get_prediction` (latest scoring). |
| `app/services/readiness.py` | `check_database` and `check_rabbitmq` (2 s socket timeout). |
| `app/api/routes/transactions.py` | `POST /api/v1/transactions`, `GET /api/v1/transactions/{id}`, `GET /api/v1/transactions/{id}/prediction`. |
| `app/api/routes/health.py`, `app/main.py` | `/health`, `/ready` (503 when a dependency is unavailable), app factory `create_app(settings)`. |
| `scripts/issue_token.py` | Mint a local development JWT for a role. |
| `tests/unit/test_transaction_schemas.py`, `test_security.py`, `tests/integration/*` | Unit + integration tests for validation, auth, RBAC, idempotency, persistence, middleware, readiness. |

## API behavior

| Endpoint | Allowed roles | Behavior |
|---|---|---|
| `POST /api/v1/transactions` | `api_client`, `admin` | New → `201` `status: "accepted"`; identical duplicate → `200` `status: "duplicate"`, one row; same id with different data → `409`; malformed/extra fields → `422`. |
| `GET /api/v1/transactions/{id}` | `api_client`, `investigator`, `auditor`, `admin` | `200` stored transaction, `404` if unknown. |
| `GET /api/v1/transactions/{id}/prediction` | same as above | Latest prediction for the transaction; `404` if transaction or prediction missing. |
| `GET /health` | public | `{"status": "ok"}`. |
| `GET /ready` | public | Checks PostgreSQL (`SELECT 1`) and RabbitMQ; `200 ready` or `503 not_ready` with per-check status. |

Missing/invalid bearer token → `401`; authenticated role not allowed → `403`.

## Key decisions

1. **Idempotency strategy.** Unique constraint on `transactions.transaction_id`
   plus compare-on-duplicate: identical payload returns the existing record
   (`created=False`), conflicting payload raises conflict (`409`). A concurrent
   insert race is handled by catching `IntegrityError`, rolling back, and
   re-reading the existing row.
2. **Sync SQLAlchemy + sync routes.** Simpler for the API; async processing is
   handled by workers (Phase 3). Session is request-scoped; `expire_on_commit=False`.
3. **Enums stored by value** (`values_callable`), VARCHAR + CHECK (no native
   Postgres enum types) so tests on SQLite and production on PostgreSQL behave
   identically.
4. **JSON/JSONB variant** so metadata columns use JSONB on PostgreSQL and JSON
   in SQLite tests.
5. **Stateless JWT RBAC.** No user table in v1 (not in spec §12); roles travel in
   signed tokens. Local tokens via `scripts/issue_token.py`. HS256 requires a
   ≥32-byte secret; placeholder default is 32+ bytes and must be replaced.
6. **Rate limit is per-process memory** (documented limitation); gateway-level
   limits still needed for multi-worker deployment.
7. **`/ready` is not rate limited** so probes always work.

## Commands

```bash
uv sync --extra ml
export DATABASE_URL=postgresql+psycopg://fraudguard:fraudguard@localhost:5432/fraudguard
uv run alembic upgrade head

uv run uvicorn app.main:app --reload --port 8000

TOKEN=$(uv run python scripts/issue_token.py --subject demo_client --role api_client)
curl -X POST http://localhost:8000/api/v1/transactions \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"transaction_id":"txn_demo_1001","customer_id":"customer_demo_101","amount":4500.00,"currency":"USD","transaction_timestamp":"2026-12-24T08:00:00Z","merchant_id":"merchant_demo_22","merchant_category":"electronics","payment_channel":"online","country":"US","device_id":"device_demo_77"}'
```

## Verification

```bash
uv run ruff check .          # All checks passed!
uv run pytest -q             # 118 passed
DATABASE_URL=sqlite+pysqlite:///data/alembic_check.db uv run alembic upgrade head
# -> Running upgrade -> 0001_initial_schema, current = 0001_initial_schema
```

Docker daemon was not running during this phase, so the migration was verified
against a scratch SQLite database (PostgreSQL-specific `CREATE EXTENSION vector`
branch is dialect-guarded); live PostgreSQL verification happens in Phase 7.

## Known limitations

- In-memory rate limiter does not coordinate across processes.
- No refresh tokens / user store; roles come from signed tokens only.
- `/ready` returns only overall per-dependency status (no error details leaked).
- Prediction endpoint returns `404` until the Phase 3 scoring worker stores one.

## Next step

Phase 3 — RabbitMQ queues/DLQ, publisher confirms, scoring worker using the
Phase 1 scorer, prediction persistence, versioned risk routing into investigation
cases, retries, and idempotent consumers.
