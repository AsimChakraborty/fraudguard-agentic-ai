# Phase 1 — Existing Model Integration & Feature Adapter

Status: complete (gate passed)
Date: December 24, 2026
Related plan: `doc/implementation-plan.md` § Phase 1
Guidelines: `doc/DEVELOPMENT_GUIDELINES.md`

## Goal

Load the existing trained LightGBM artifact (`model/LightGBM_gridsearch_model.joblib`)
and produce a fraud probability in `[0, 1]` from API-shaped (FR-01) transaction
records, with recorded model/adapter/threshold versions and deterministic behavior.

## What was built

| File | Responsibility |
|---|---|
| `app/services/feature_adapter.py` | Deterministic mapping from FR-01 fields to the model's exact 30-feature vector (`Time`, `V1`..`V28`, `Amount`). Validates required fields, numeric `amount`, ISO-8601 timestamp, and finiteness. |
| `app/services/model_loader.py` | Loads the joblib artifact once per process, validates feature count, runs single/batch inference, returns `RiskScore` with model name, model version, feature-adapter version, latency, and UTC `scored_at`. |
| `app/core/thresholds.py` | Pydantic models + loader for versioned threshold YAML (`policies/thresholds/<version>.yaml`) and `route_score()` mapping score → `normal` / `monitoring` / `investigation`. |
| `policies/thresholds/v1.yaml` | Placeholder FR-03 thresholds (`low_max: 0.30`, `investigation_min: 0.70`), explicitly marked `placeholder_unvalidated`. |
| `scripts/model_smoke.py` | Gate script: loads artifact, scores the spec demo transaction plus synthetic samples, prints JSON with score, risk band, versions, latency. |
| `tests/unit/test_feature_adapter.py` | Adapter shape/order, determinism, field mapping, batch shape, missing/invalid input rejection. |
| `tests/unit/test_model_loader.py` | Artifact loading, caching, score range `[0, 1]`, determinism, batch vs single consistency, bad input rejection. |
| `tests/unit/test_thresholds.py` | Config loading/validation and routing at all band boundaries. |
| `tests/evaluation/test_evaluation_artifacts.py` | Verifies existing `model/evaluation_results.csv` metrics are present and well-formed. |

## Key decisions

1. **No retraining.** The existing artifact is used as-is. `scikit-learn` is
   pinned to `1.6.1` (the version recorded in the pickled estimator warning) to
   avoid unpickling drift; `lightgbm` is `4.7.0`.
2. **Feature bridge.** The artifact expects ULB columns `Time, V1..V28, Amount`.
   `Time` is seconds since midnight from `transaction_timestamp`; `Amount` is the
   raw `amount`; `V1..V28` are synthesized deterministically from SHA-256 over
   `transaction_id`, `customer_id`, `merchant_id`, `merchant_category`,
   `payment_channel`, `country`, and `device_id`, then drawn from a PCG64
   generator (`N(0, 1.5)`, clipped to `[-10, 10]`) matching ULB component scale.
   This is a documented synthetic bridge, **not** a validated production feature
   mapping.
3. **Version metadata.** `MODEL_NAME = "LightGBM"`, `model_version` from
   `MODEL_VERSION` (default `1.0`), `FEATURE_ADAPTER_VERSION = "1.0"`,
   `threshold_version` from `THRESHOLD_VERSION` (default `v1`).
4. **Dependency extras split.** `uv sync --extra ml` installs LightGBM,
   scikit-learn, joblib; `sentence-transformers` moved to the `rag` extra so the
   Phase 1 environment stays light (no torch download).
5. **Placeholder thresholds.** `v1.yaml` is explicitly unvalidated and must be
   revisited with validation data before any real use.

## Existing model metrics (from `model/evaluation_results.csv`)

Model: LightGBM — precision 0.0289, recall 0.8367, F1 0.0559, PR-AUC 0.0662,
ROC-AUC 0.8824; confusion matrix TN 54,108 / FP 2,756 / FN 16 / TP 82;
recall at 1,000 review capacity 0.7959; mean batch latency 1.30 ms.

## Verification

```bash
uv sync --extra ml
uv run ruff check .              # All checks passed!
uv run pytest -q                 # 58 passed
uv run python -m scripts.model_smoke
```

Smoke output (summary): demo transaction `txn_demo_1001` scored with the
configured artifact, `risk_score` in `[0, 1]`, risk band resolved through `v1`
thresholds, model/adapter/threshold versions present, latency recorded.

## Known limitations

- The synthetic transaction set typically scores near `0.0` because the ULB
  model is extremely imbalanced and random synthetic `V` features rarely cross
  the learned split; Phase 3 routing tests should not rely on random synthetic
  transactions landing in the investigation band (use controlled fixtures or
  stubbed scores for boundary tests).
- The `V1..V28` derivation carries no real behavioral signal; it exists only to
  satisfy the model's input schema for the portfolio build.
- Threshold values are placeholders from spec FR-03 and are not validated.

## Next step

Phase 2 — PostgreSQL schema/models, Alembic migration (including `vector`
extension prep), transaction ingestion API with idempotency, and RBAC.
