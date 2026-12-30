"""Load the existing LightGBM fraud model artifact and score transactions."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

import joblib
import numpy as np

from app.core.config import Settings, get_settings
from app.services.feature_adapter import (
    FEATURE_ADAPTER_VERSION,
    MODEL_FEATURE_COUNT,
    transaction_to_features,
)

MODEL_NAME = "LightGBM"


class ModelLoadError(RuntimeError):
    """Raised when the model artifact is missing, unreadable, or incompatible."""


class ModelScoringError(RuntimeError):
    """Raised when model inference fails or returns an invalid probability."""


@dataclass(frozen=True, slots=True)
class RiskScore:
    """Result of scoring one transaction."""

    risk_score: float
    model_name: str
    model_version: str
    feature_adapter_version: str
    latency_ms: float
    scored_at: datetime


def load_model_artifact(path: Path) -> Any:
    """Load and validate a joblib model artifact from `path`."""
    if not path.is_file():
        raise ModelLoadError(f"model artifact not found: {path}")
    try:
        model = joblib.load(path)
    except Exception as exc:  # joblib can raise many unpickling errors
        raise ModelLoadError(f"failed to load model artifact {path}: {exc}") from exc

    if not hasattr(model, "predict_proba"):
        raise ModelLoadError(f"model artifact does not expose predict_proba: {path}")
    n_features = getattr(model, "n_features_in_", None)
    if n_features is not None and int(n_features) != MODEL_FEATURE_COUNT:
        raise ModelLoadError(
            f"model expects {n_features} features, adapter produces {MODEL_FEATURE_COUNT}"
        )
    return model


@lru_cache(maxsize=4)
def _cached_model(path_str: str) -> Any:
    return load_model_artifact(Path(path_str))


def get_model(settings: Settings | None = None) -> Any:
    """Return the model for the configured artifact path, loading it once per process."""
    resolved = settings or get_settings()
    return _cached_model(str(resolved.model_artifact_full_path))


def clear_model_cache() -> None:
    """Clear the in-process model cache (useful for tests and model reloads)."""
    _cached_model.cache_clear()


def _positive_probabilities(model: Any, features: np.ndarray) -> np.ndarray:
    try:
        raw = model.predict_proba(features)
    except Exception as exc:
        raise ModelScoringError(f"model inference failed: {exc}") from exc

    probabilities = np.asarray(raw, dtype=np.float64)
    if probabilities.ndim != 2 or probabilities.shape[1] < 2:
        raise ModelScoringError("model predict_proba returned an unexpected shape")
    positive = probabilities[:, 1]
    if not np.isfinite(positive).all() or ((positive < 0.0) | (positive > 1.0)).any():
        raise ModelScoringError("model returned probabilities outside [0, 1]")
    return positive


class FraudScorer:
    """Scores transactions with a loaded model and records version metadata."""

    def __init__(
        self,
        model: Any,
        *,
        model_version: str,
        model_name: str = MODEL_NAME,
        feature_adapter_version: str = FEATURE_ADAPTER_VERSION,
    ) -> None:
        self._model = model
        self.model_name = model_name
        self.model_version = model_version
        self.feature_adapter_version = feature_adapter_version

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> FraudScorer:
        """Build a scorer using the configured model artifact and version."""
        resolved = settings or get_settings()
        return cls(get_model(resolved), model_version=resolved.model_version)

    def score_features(self, features: np.ndarray) -> float:
        """Score a single `(30,)` feature vector and return the fraud probability."""
        matrix = np.asarray(features, dtype=np.float64)
        if matrix.ndim == 1:
            matrix = matrix.reshape(1, -1)
        if matrix.ndim != 2 or matrix.shape[1] != MODEL_FEATURE_COUNT:
            raise ModelScoringError(
                f"expected feature matrix with {MODEL_FEATURE_COUNT} columns, got {matrix.shape}"
            )
        if not np.isfinite(matrix).all():
            raise ModelScoringError("feature matrix contains non-finite values")
        return float(_positive_probabilities(self._model, matrix)[0])

    def score_transaction(self, transaction: Any) -> RiskScore:
        """Transform and score a transaction, recording latency and version metadata."""
        started = time.perf_counter()
        features = transaction_to_features(transaction)
        risk_score = self.score_features(features)
        latency_ms = (time.perf_counter() - started) * 1000.0
        return RiskScore(
            risk_score=risk_score,
            model_name=self.model_name,
            model_version=self.model_version,
            feature_adapter_version=self.feature_adapter_version,
            latency_ms=latency_ms,
            scored_at=datetime.now(UTC),
        )

    def score_transactions(self, transactions: list[Any]) -> list[RiskScore]:
        """Transform and score several transactions in one batched inference call."""
        if not transactions:
            return []
        started = time.perf_counter()
        matrix = np.vstack([transaction_to_features(txn) for txn in transactions])
        probabilities = _positive_probabilities(self._model, matrix)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        scored_at = datetime.now(UTC)
        per_item_latency = elapsed_ms / len(transactions)
        return [
            RiskScore(
                risk_score=float(probability),
                model_name=self.model_name,
                model_version=self.model_version,
                feature_adapter_version=self.feature_adapter_version,
                latency_ms=per_item_latency,
                scored_at=scored_at,
            )
            for probability in probabilities
        ]
