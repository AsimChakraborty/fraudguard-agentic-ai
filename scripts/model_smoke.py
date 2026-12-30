"""Smoke check for Phase 1: load the existing model, score sample transactions.

Run with:  uv run python -m scripts.model_smoke
"""

from __future__ import annotations

import json
import sys

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.core.thresholds import load_thresholds, route_score
from app.services.model_loader import FraudScorer
from scripts.seed_synthetic import generate_transactions

DEMO_TRANSACTION = {
    "transaction_id": "txn_demo_1001",
    "customer_id": "customer_demo_101",
    "amount": 4500.00,
    "currency": "USD",
    "transaction_timestamp": "2026-12-24T08:00:00Z",
    "merchant_id": "merchant_demo_22",
    "merchant_category": "electronics",
    "payment_channel": "online",
    "country": "US",
    "device_id": "device_demo_77",
}


def main() -> int:
    settings = get_settings()
    configure_logging(
        settings.log_level,
        log_dir=settings.log_dir_full_path,
        log_filename="model_smoke.log",
        log_to_file=settings.log_to_file,
        max_bytes=settings.log_max_bytes,
        backup_count=settings.log_backup_count,
    )
    try:
        scorer = FraudScorer.from_settings(settings)
        thresholds = load_thresholds(settings.threshold_version)
        transactions = [DEMO_TRANSACTION, *generate_transactions(3, seed=39)]
        results = scorer.score_transactions(transactions)
    except Exception as exc:
        print(f"model smoke failed: {exc}", file=sys.stderr)
        return 1

    output = []
    for txn, result in zip(transactions, results, strict=True):
        output.append(
            {
                "transaction_id": txn["transaction_id"],
                "risk_score": round(result.risk_score, 6),
                "risk_band": route_score(thresholds, result.risk_score).value,
                "model_name": result.model_name,
                "model_version": result.model_version,
                "feature_adapter_version": result.feature_adapter_version,
                "threshold_version": thresholds.version,
                "latency_ms": round(result.latency_ms, 4),
                "scored_at": result.scored_at.isoformat(),
            }
        )
    print(
        json.dumps(
            {"model_artifact": str(settings.model_artifact_path), "scores": output},
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
