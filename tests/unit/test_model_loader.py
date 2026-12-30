from pathlib import Path

import numpy as np
import pytest

from app.core.config import Settings
from app.services.feature_adapter import MODEL_FEATURE_COUNT, transaction_to_features
from app.services.model_loader import (
    MODEL_NAME,
    FraudScorer,
    ModelLoadError,
    ModelScoringError,
    clear_model_cache,
    get_model,
    load_model_artifact,
)
from scripts.seed_synthetic import generate_transactions

PROJECT_ROOT = Path(__file__).resolve().parents[2]

BASE_TXN = {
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

pytestmark = pytest.mark.ml


@pytest.fixture(scope="module")
def scorer() -> FraudScorer:
    clear_model_cache()
    return FraudScorer.from_settings(Settings(_env_file=None))


def test_artifact_path_exists_and_loads():
    settings = Settings(_env_file=None)
    assert settings.model_artifact_full_path.is_file()
    model = load_model_artifact(settings.model_artifact_full_path)
    assert hasattr(model, "predict_proba")
    assert int(model.n_features_in_) == MODEL_FEATURE_COUNT


def test_missing_artifact_raises(tmp_path: Path):
    with pytest.raises(ModelLoadError, match="not found"):
        load_model_artifact(tmp_path / "missing.joblib")


def test_get_model_is_cached():
    clear_model_cache()
    first = get_model(Settings(_env_file=None))
    second = get_model(Settings(_env_file=None))
    assert first is second
    clear_model_cache()


def test_score_transaction_returns_valid_risk_score(scorer: FraudScorer):
    result = scorer.score_transaction(BASE_TXN)
    assert 0.0 <= result.risk_score <= 1.0
    assert result.model_name == MODEL_NAME
    assert result.model_version == "1.0"
    assert result.feature_adapter_version == "1.0"
    assert result.latency_ms >= 0.0
    assert result.scored_at.tzinfo is not None


def test_scoring_is_deterministic(scorer: FraudScorer):
    first = scorer.score_transaction(BASE_TXN)
    second = scorer.score_transaction(BASE_TXN)
    assert first.risk_score == pytest.approx(second.risk_score)


def test_batch_scoring_in_range_and_matches_single(scorer: FraudScorer):
    transactions = [BASE_TXN, *generate_transactions(5, seed=39)]
    batch = scorer.score_transactions(transactions)
    assert len(batch) == len(transactions)
    assert all(0.0 <= item.risk_score <= 1.0 for item in batch)
    single = scorer.score_transaction(transactions[0])
    assert batch[0].risk_score == pytest.approx(single.risk_score)


def test_empty_batch_returns_empty(scorer: FraudScorer):
    assert scorer.score_transactions([]) == []


def test_score_features_rejects_wrong_feature_count(scorer: FraudScorer):
    with pytest.raises(ModelScoringError, match="expected feature matrix"):
        scorer.score_features(np.zeros(MODEL_FEATURE_COUNT - 1))


def test_score_features_rejects_non_finite_values(scorer: FraudScorer):
    features = np.zeros(MODEL_FEATURE_COUNT)
    features[0] = np.nan
    with pytest.raises(ModelScoringError, match="non-finite"):
        scorer.score_features(features)


def test_score_features_accepts_1d_and_2d(scorer: FraudScorer):
    features = transaction_to_features(BASE_TXN)
    assert scorer.score_features(features) == pytest.approx(
        scorer.score_features(features.reshape(1, -1))
    )
