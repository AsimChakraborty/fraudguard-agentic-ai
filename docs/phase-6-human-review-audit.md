# Phase 6 — Human Review, Audit Logging & Security Hardening

Status: complete (gate verified with integration tests against in-memory SQLite)
Date: December 29, 2026
Related plan: `doc/implementation-plan.md` § Phase 6
Related spec: `doc/spec.md` FR-07, FR-08, §11, §14
Guidelines: `doc/DEVELOPMENT_GUIDELINES.md`

## Goal

Give investigators an auditable review workflow over high-risk cases while
recording every consequential event in `audit_events` without leaking secrets or
unnecessary PII.

## What was built

| File | Responsibility |
|---|---|
| `app/db/models.py`, `alembic/versions/0003_case_review_fields.py` | Added `reviewed_at` and `review_notes` to `investigation_cases` (`alembic upgrade head` applies it). |
| `app/schemas/case.py` | `CaseRead`, `CaseListResponse`, `CaseReviewRequest` (`outcome` limited to final statuses, notes ≤ 2000, extra fields rejected), `ReportRead`. |
| `app/services/case_service.py` | `list_cases` (status filter, `limit`/`offset`, newest first, total count), `record_review` (transition guard: only `pending_human_review` → `confirmed_fraud`/`not_fraud`/`inconclusive`, sets reviewer id, timestamp, notes; writes `review_recorded`). |
| `app/api/routes/cases.py` | `GET /api/v1/cases`, `GET /api/v1/cases/{id}`, `GET /api/v1/cases/{id}/report`, `POST /api/v1/cases/{id}/review`; RBAC read roles `investigator`/`auditor`/`admin`, review role `investigator` only. |
| `app/api/routes/transactions.py` | Writes `transaction_received` for newly created transactions (actor = authenticated client subject; no duplicate event on idempotent replay). |
| `workers/scoring_worker.py` | Writes `prediction_scored` (model name/version, score, threshold version, risk band) and `case_created`; writes `scoring_failed` with `disposition` (`retry_scheduled`, `retry_enqueue_failed`, `dead_lettered`) and error type. |
| `workers/investigation_worker.py` | Writes `investigation_retry_scheduled` alongside existing `investigation_failed`; existing `investigation_started` retained. |
| `agents/graph.py` | Writes one `agent_tool_call` audit event per tool call with tool name, status, ISO timestamp, truncated error, and `retrieved_document_ids` for policy searches. |
| `agents/tools/reports.py` | `report_created` metadata now includes `report_schema_version`. |
| `tests/integration/test_cases_api.py` | 15 tests: auth/RBAC per role, listing filters/pagination, case/report reads, happy-path review, all outcomes, blank notes, repeat review 409, non-reviewable statuses 409, payload validation 422, 404s, audit event shape, intake audit dedupe. |

## Review workflow

1. Investigator reads the case and stored report via `GET /api/v1/cases/{id}` and
   `GET /api/v1/cases/{id}/report`.
2. Investigator calls `POST /api/v1/cases/{id}/review` with `outcome` and optional
   `review_notes`.
3. Service enforces `pending_human_review` → final status, stores reviewer,
   `reviewed_at`, notes, and `review_recorded` in one transaction.
4. A second review, or review of a case in any other status, returns `409`.

Audit metadata deliberately excludes bearer tokens, API keys, full notes text
(records `notes_present` only), and card data.

## Commands

```bash
uv run alembic upgrade head
uv run uvicorn app.main:app --port 8000
uv run python scripts/issue_token.py --subject investigator_jane --role investigator
```

Example:

```bash
curl -X POST http://localhost:8000/api/v1/cases/<case_id>/review \
  -H "Authorization: Bearer <investigator_token>" \
  -H "Content-Type: application/json" \
  -d '{"outcome":"confirmed_fraud","review_notes":"Device reused across accounts"}'
```

## Verification

```bash
uv run ruff check .          # All checks passed!
uv run pytest -q             # 226 passed (Phase 7 tests included)
```

## Known limitations

- Review notes are stored on the case row; audit rows only record their presence
  and the outcome.
- No dedicated audit-log read endpoint is exposed yet; audit rows are verified via
  the database in tests.
- `GET /api/v1/cases` is offset-paginated; large volumes would benefit from
  cursor pagination.

## Next step

Phase 7 — Docker Compose, Prometheus metrics, Grafana dashboard, and load test.
