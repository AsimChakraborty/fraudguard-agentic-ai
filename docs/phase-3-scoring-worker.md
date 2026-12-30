# Phase 3 — RabbitMQ, Scoring Worker & Risk Routing

Status: complete (gate passed on logic + fakes; live broker verification deferred to Phase 7)
Date: December 24, 2026
Related plan: `doc/implementation-plan.md` § Phase 3
Guidelines: `doc/DEVELOPMENT_GUIDELINES.md`

## Goal

Process submitted transactions asynchronously: publish a scoring job after
commit, let a worker score with the existing model, persist the prediction
before acknowledging, route the score through versioned thresholds, and queue
investigation-band transactions safely under at-least-once delivery.

## What was built

| File | Responsibility |
|---|---|
| `app/messaging/queues.py` | Topology constants, `RetryPolicy` (bounded attempts, exponential backoff), `QueueTopology`, `declare_topology()` declaring durable exchanges/queues, per-queue DLX/DLQ, and retry queues with TTL + dead-letter back to work queues. |
| `app/messaging/messages.py` | Typed `JobMessage` envelope (`score_transaction` / `investigate_case`), persistent + correlated AMQP properties, `x-attempt` header handling, strict `parse_job_message` validation (`InvalidMessageError`). |
| `app/messaging/publisher.py` | `PublisherProtocol`, `RabbitPublisher` (lazy connect, publisher confirms, `mandatory=True`, persistent messages, reconnect-on-next-call after failure), process-wide `get_publisher()` / `reset_publisher()`. |
| `app/services/case_service.py` | Deterministic `make_case_id(transaction_id)` and idempotent `get_or_create_investigation_case()` backed by the unique transaction constraint. |
| `workers/scoring_worker.py` | `process_scoring_job()` (score → persist prediction → route → create case/publish investigation), `handle_scoring_delivery()` (parse, ack, retry with backoff, dead-letter), `ScoringWorker` (pika consumer, prefetch 1, graceful SIGINT/SIGTERM shutdown), `main()` entrypoint. |
| `app/api/routes/transactions.py`, `app/api/dependencies.py` | `POST /api/v1/transactions` now publishes a scoring job after DB commit with `X-Correlation-ID` propagation; publish failure → `503` with retry-safe message; `PublisherDep`. |
| `app/services/transaction_service.py` | Added `get_prediction_for_model()` for consumer idempotency. |
| `app/core/config.py`, `.env.example` | `MAX_DELIVERY_ATTEMPTS` (default 3), `RETRY_BACKOFF_MS` (default 1000). |
| `tests/unit/test_messaging.py` | Backoff, topology declaration, envelope roundtrip, malformed-message rejection, publisher confirms/persistence/failure handling. |
| `tests/integration/test_scoring_worker.py` | Scoring + prediction persistence, all three risk bands, case creation + investigation publish, duplicate delivery idempotency, missing transaction → DLQ, retry scheduling, retries exhausted → DLQ, retry publish failure → DLQ, ack-after-persist. |
| `tests/integration/test_transactions_api.py` | API → publish scoring job, correlation ID propagation, conflict does not publish, publish failure → `503` retryable via duplicate submission. |
| `tests/integration/conftest.py` | `FakePublisher` injected through the `get_publisher` dependency override. |

## Queue topology

- Main direct durable exchange `fraudguard.jobs`
  - `fraudguard.scoring` (routing key `scoring`)
  - `fraudguard.investigation` (routing key `investigation`)
- Dead-letter direct durable exchange `fraudguard.dlx`
  - `fraudguard.scoring.dlq`, `fraudguard.investigation.dlq`
  - Work queues dead-letter to it via `x-dead-letter-exchange` / routing key.
- Retry direct durable exchange `fraudguard.retry`
  - `fraudguard.<job>.retry.<attempt>` with `x-message-ttl = base_delay_ms * 2^(attempt-1)`,
    dead-lettering back to the main exchange; up to `max_attempts - 1` retry queues.
- Message headers carry `x-attempt` (starts at 1, incremented on each retry).
  Messages are persistent (`delivery_mode=2`) with `message_id` and
  `correlation_id`.

## Worker semantics

1. Parse + validate message. Invalid → nack (`requeue=False`) → DLQ.
2. Load transaction. Missing → `PermanentJobError` → DLQ (no retry).
3. Idempotency: if a prediction already exists for
   `(transaction_id, model_name, model_version)`, reuse it; race-safe via unique
   constraint + rollback re-read.
4. Otherwise score with `FraudScorer`, persist `predictions` (model name/version,
   score quantized to 5 dp, threshold version, `scored_at`) and commit **before**
   ack.
5. Route via `route_score(thresholds, score)`:
   - `normal` / `monitoring` → prediction stays stored, no case.
   - `investigation` → `get_or_create_investigation_case()` and publish
     `investigate_case` job when the case is new or still `pending_investigation`
     (so a retry after a failed publish republishes safely; the Phase 4
     investigation consumer must be idempotent per case).
6. On transient failure: if `attempt < max_attempts`, republish original body to
   `fraudguard.retry` with incremented `x-attempt`, then ack original; if retries
   exhausted or retry publish fails → nack to DLQ.
7. Graceful shutdown: SIGINT/SIGTERM sets stop flag; prefetch 1 means at most one
   in-flight message completes before the consumer cancels and connection closes.

## API change

`POST /api/v1/transactions` now:
- persists the transaction, then publishes a scoring job (commit-then-publish),
- echoes/propagates `X-Correlation-ID` (generated if absent),
- publishes on identical duplicate submissions too (worker is idempotent; allows
  retrying after a previous publish failure),
- returns `503` (`"transaction stored but scoring queue unavailable; retry submission"`)
  if publishing fails; no publish on `409` conflicts.

## Verification

```bash
uv run ruff check .          # All checks passed!
uv run pytest -q             # 152 passed
```

End-to-end covered with an in-memory SQLite DB, the real trained model, and a
recording publisher/delivery channel: score → prediction persisted with model
version + timestamp → investigation band creates deterministic case and
publishes investigation job; duplicate deliveries create no duplicate
predictions/cases; invalid/missing jobs and exhausted retries dead-letter.

Live RabbitMQ was **not** exercised in this phase because the Docker daemon was
not running on this machine; topology/confirm/consume code paths are covered
with fake pika channel/connection objects and will be validated against a real
broker in Phase 7 Compose.

## Known limitations

- Commit-then-publish can leave a stored transaction unqueued if the broker is
  unavailable; mitigated by retryable duplicate submission and the `503` response
  (a transactional outbox is a future upgrade).
- Duplicate scoring deliveries while a case is still `pending_investigation`
  republish investigation jobs; Phase 4's investigation consumer must dedupe per
  case (unique report/case constraints).
- Empty queues/retry TTL delays are real-time based; tests use fake channels and
  do not wait on RabbitMQ TTLs.
- Threshold routing uses the worker's currently loaded threshold config; version
  is recorded on the prediction.

## Next step

Phase 4 — LangGraph investigation agent with approved tools, Groq API LLM
client, structured report validation, and the investigation worker consuming the
`fraudguard.investigation` queue with idempotent case processing.
