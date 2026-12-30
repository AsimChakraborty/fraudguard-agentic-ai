# Phase 4 — Investigation Agent (LangGraph + Tools, Groq API)

Status: complete (gate passed with a stubbed LLM; live Groq verification requires `GROQ_API_KEY` in `.env`)
Date: December 29, 2026
Related plan: `doc/implementation-plan.md` § Phase 4
Guidelines: `doc/DEVELOPMENT_GUIDELINES.md`

## Goal

Turn a queued investigation case into a bounded, tool-using agent run that
gathers evidence, produces a structured report separating observed facts,
model outputs, hypotheses, limitations, and missing evidence, and persists the
report before the worker acknowledges the job.

## What was built

| File | Responsibility |
|---|---|
| `agents/state.py` | Typed `InvestigationState` carried through LangGraph nodes (case, transaction, prediction, evidence, tool calls, analysis, drafts, report, errors, step count). |
| `agents/tools/context.py`, `base.py` | `ToolContext` with caller principal, case/customer scope, reference timestamp, run id, retriever, result/timeout bounds. `Tool` base class + `execute_tool` with Pydantic input validation, RBAC, PostgreSQL `statement_timeout`, elapsed timeout, and typed `Tool*` errors. |
| `agents/tools/transactions.py` | `get_transaction`, `get_customer_history` (bounded window/limit, excludes target), `get_customer_aggregates` (baseline excludes target), `compare_transaction_behavior` (deterministic ratios/z-score/new-entity flags/deviations). |
| `agents/tools/policies.py` | `search_fraud_policies` with `PolicyRetriever` protocol and `NullPolicyRetriever` stub; returns `available`, passages, `evidence_ref`, and an explicit unavailable note; Phase 5 wires the Qdrant retriever. |
| `agents/tools/reports.py` | `create_investigation_report` validated write tool: schema + case/transaction/scope checks, idempotent on `(case_id, agent_run_id)`, sets case `pending_human_review`, writes `report_created` audit event. |
| `agents/prompts/v1.py`, `__init__.py` | `PROMPT_VERSION = "v1"`; system prompt with anti-injection rules and JSON shape; `wrap_untrusted` escapes `<`/`>` and wraps case, transaction, evidence, allowed evidence IDs, and tool errors as data-only blocks. |
| `agents/schemas.py` | `LLMAnalysis` validation models (facts, findings, hypotheses, limitations, missing evidence, recommendation, policy references). |
| `agents/llm.py` | `GroqLLMClient` using the `groq` SDK with `GROQ_API_KEY`, `GROQ_MODEL`, timeout, JSON mode, bounded retries/backoff on transient/timeouts/rate limits, and `LLMUnavailableError` / `LLMInvalidOutputError` failures without logging secrets. |
| `agents/errors.py` | Typed agent/LLM errors: permanent investigation failure, step limit, timeout, report validation, LLM unavailable/invalid output. |
| `agents/graph.py` | LangGraph `StateGraph`: `load_case` → `gather_evidence` → `analyze` → `draft_report` → `validate_report` → `persist_report`. Enforces max steps and wall-clock budget; checkpoints merged state after every node for resume. Deterministically copies model outputs from the stored prediction, grounds facts/findings/hypotheses to known evidence refs, drops ungrounded items and unresolved policy references, and always adds the preliminary-investigation limitation. |
| `app/services/agent_state_service.py`, `app/db/models.py`, `alembic/versions/0002_investigation_agent_state.py` | `investigation_agent_states` table (one resumable checkpoint per case: `agent_run_id`, `prompt_version`, `state_json`, `step_count`, `state_status`) + start/resume/progress/status helpers. |
| `app/services/audit_service.py` | `record_audit_event` helper used for agent lifecycle events. |
| `app/services/case_service.py` | Added case lookup, latest/per-run report lookup, final-review status set, and status setter. |
| `app/schemas/report.py` | Extended report schema: `model_outputs`, `observed_facts`, `hypotheses`, `missing_evidence` alongside existing `findings` (evidence required), `policy_references`, `limitations`, `model`, `recommendation`, `status`. Backwards-compatible defaults keep the §11.3 example valid. |
| `workers/investigation_worker.py` | Consumes `fraudguard.investigation`; `process_investigation_job` (idempotent skip for reviewed/pending-review cases, status transitions, audit events), `handle_investigation_delivery` (ack after persist, retry with backoff, DLQ), `InvestigationWorker` (pika consumer, prefetch 1, graceful SIGINT/SIGTERM), `main()` entrypoint. |
| `app/core/config.py`, `.env.example` | Added `GROQ_TIMEOUT_SECONDS`, `GROQ_MAX_ATTEMPTS`, `AGENT_MAX_STEPS`, `AGENT_TIMEOUT_SECONDS`, `AGENT_TOOL_TIMEOUT_SECONDS`, `AGENT_HISTORY_LIMIT`. |
| `tests/unit/test_agent_llm.py`, `test_agent_tools_unit.py`, `test_report_schema.py`, `tests/integration/test_investigation_agent.py` | Groq client timeout/retry/JSON failures; input validation, RBAC, scope, timeout; prompt wrapping/injection escaping; report schema separation; tool behavior; idempotent report persistence; graph run, grounding filters, policy resolution, step/time bounds, resume after LLM failure; worker transitions, error audit, delivery ack/retry/DLQ. |

## Agent flow

1. **load_case** — loads case, transaction, and prediction from Postgres; missing records are permanent failures.
2. **gather_evidence** — invokes approved read-only tools with a scoped investigator principal:
   target transaction, customer history window, customer aggregates, deterministic behavior comparison, policy search (stub in Phase 4). Tool failures are captured in `errors` / `tool_calls` and become missing-evidence notes instead of crashing the run.
3. **analyze** — sends versioned v1 prompts to Groq with all case/transaction/evidence/error content wrapped as untrusted JSON data; validates the returned JSON against `LLMAnalysis`.
4. **draft_report** — builds the report deterministically from the stored prediction (model outputs never come from the LLM), grounds all cited evidence against gathered evidence IDs, drops ungrounded items/unresolved policy citations with limitation notes, adds a deterministic observed fact and the mandatory limitation.
5. **validate_report** — validates against `InvestigationReportSchema`.
6. **persist_report** — calls `create_investigation_report`, which idempotently stores `investigation_reports` (`agent_run_id`, `prompt_version`, `report_json`) and sets the case to `pending_human_review`.

Every node wrapper enforces `AGENT_MAX_STEPS` and `AGENT_TIMEOUT_SECONDS`, then
persists `investigation_agent_states.state_json`. A retry resumes the same
`agent_run_id` and skips completed steps (for example, evidence is not
re-gathered after an LLM outage).

## Worker semantics

- Consumes `fraudguard.investigation` (prefetch 1) using the Phase 3 topology.
- Invalid messages, unexpected job types, and missing cases are dead-lettered without retry.
- Cases in final review statuses (`confirmed_fraud`, `not_fraud`, `inconclusive`) or already `pending_human_review` with a report are acknowledged and skipped (idempotent redelivery).
- Otherwise: `pending_investigation` → `investigating` → graph → `pending_human_review` on success; failures mark the case `error` with an `investigation_failed` audit event (`error_type`, `correlation_id`, run id) and either republish to the retry queue with incremented `x-attempt` or dead-letter when retries are exhausted.
- The message is acknowledged only after the report is persisted (or for a deliberate skip).

## Commands

```bash
uv run alembic upgrade head          # includes 0002_investigation_agent_state
uv run python -m workers.investigation_worker
```

Required for live runs: `GROQ_API_KEY` in `.env` (never committed). Without a
key the worker still starts, marks attempted cases `error` with an audit event,
and follows the normal retry/DLQ path so an operator can supply the key and
resubmit/redeliver.

## Verification

```bash
uv run ruff check .          # All checks passed!
uv run pytest -q             # 192 passed
DATABASE_URL=sqlite+pysqlite:///... uv run alembic upgrade head
# -> 0001_initial_schema -> 0002_investigation_agent_state (head)
```

The gate is verified with stubbed LLMs: a queued case produces a schema-valid,
evidence-linked report, duplicate delivery creates no duplicate report, and
failed runs set `error` with an `investigation_failed` audit event. Live Groq
was not called in this environment because no `GROQ_API_KEY` is configured.

## Known limitations

- Without a seeded Qdrant collection, policy search returns `available: false`; reports flag this in `missing_evidence`. Phase 5 wires Qdrant ingestion/retrieval.
- Agent execution is synchronous inside the worker; the graph timeout is checked at node boundaries and through the Groq client timeout rather than pre-empting an in-flight library call.
- The graph persists checkpoints per case and reuses an in-progress `agent_run_id`; a permanently failed run stays `error` until redelivered or reset.
- Audit coverage in this phase is agent lifecycle/report events and error events; full per-tool-call audit logging remains scheduled for Phase 6.
- SQLite ignores PostgreSQL `SET LOCAL statement_timeout`; production query timeouts rely on that PostgreSQL setting.

## Next step

Phase 5 — policy knowledge base on Qdrant: seed sample policies, chunk/embed
into the `fraudguard_policies` collection, and implement `PolicyRetriever` so
`search_fraud_policies` returns traceable passages that resolve in report
`policy_references`.
