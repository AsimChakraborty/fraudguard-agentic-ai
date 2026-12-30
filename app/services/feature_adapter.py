"""Deterministic adapter from FR-01 transaction fields to the existing model schema.

The existing artifact (`model/LightGBM_gridsearch_model.joblib`) was trained on
the ULB Credit Card Fraud dataset with 30 columns in this exact order:
`Time`, `V1`..`V28`, `Amount`.

The ingestion API does not receive ULB PCA components (`V1`..`V28`), so this
module derives a deterministic synthetic vector for them from the transaction
metadata. This is a documented synthetic bridge for the portfolio build — it is
not a validated production feature mapping.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

import numpy as np

FEATURE_ADAPTER_VERSION = "1.0"

V_FEATURE_COLUMNS: tuple[str, ...] = tuple(f"V{i}" for i in range(1, 29))
MODEL_FEATURE_COLUMNS: tuple[str, ...] = ("Time", *V_FEATURE_COLUMNS, "Amount")
MODEL_FEATURE_COUNT: int = len(MODEL_FEATURE_COLUMNS)

REQUIRED_TRANSACTION_FIELDS: tuple[str, ...] = (
    "transaction_id",
    "customer_id",
    "amount",
    "transaction_timestamp",
    "merchant_id",
    "merchant_category",
    "payment_channel",
    "country",
    "device_id",
)

_V_DERIVATION_FIELDS: tuple[str, ...] = (
    "transaction_id",
    "customer_id",
    "merchant_id",
    "merchant_category",
    "payment_channel",
    "country",
    "device_id",
)

_V_SCALE = 1.5
_V_CLIP = 10.0


class FeatureAdapterError(ValueError):
    """Raised when a transaction cannot be converted to model features."""


def _get_field(record: Any, name: str) -> Any:
    """Read a field from a mapping or an object (e.g. a Pydantic model)."""
    if isinstance(record, Mapping):
        return record.get(name)
    return getattr(record, name, None)


def _parse_timestamp(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value.strip():
        normalized = value.strip().replace("Z", "+00:00")
        try:
            return datetime.fromisoformat(normalized)
        except ValueError as exc:
            raise FeatureAdapterError(f"invalid transaction_timestamp: {value!r}") from exc
    raise FeatureAdapterError("transaction_timestamp must be an ISO-8601 string or datetime")


def _finite_amount(value: Any) -> float:
    try:
        amount = float(value)
    except (TypeError, ValueError) as exc:
        raise FeatureAdapterError(f"amount must be numeric, got {value!r}") from exc
    if not math.isfinite(amount):
        raise FeatureAdapterError("amount must be finite")
    return amount


def _seconds_since_midnight(timestamp: datetime) -> float:
    return float(
        timestamp.hour * 3600
        + timestamp.minute * 60
        + timestamp.second
        + timestamp.microsecond / 1_000_000
    )


def _derive_v_features(record: Any) -> np.ndarray:
    """Deterministically synthesize V1..V28 from transaction metadata.

    Uses SHA-256 over a canonical field string and a seeded PCG64 generator so
    the same transaction always maps to the same vector across processes.
    """
    canonical = "|".join(
        f"{name}={_get_field(record, name)!s}" for name in _V_DERIVATION_FIELDS
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).digest()
    seed = int.from_bytes(digest[:8], "big")
    rng = np.random.Generator(np.random.PCG64(seed))
    values = rng.normal(loc=0.0, scale=_V_SCALE, size=len(V_FEATURE_COLUMNS))
    return np.clip(values, -_V_CLIP, _V_CLIP)


def transaction_to_features(transaction: Any) -> np.ndarray:
    """Convert one transaction record into a `(30,)` float64 model feature vector.

    Args:
        transaction: Mapping or object exposing the FR-01 transaction fields.

    Returns:
        NumPy array ordered exactly as `MODEL_FEATURE_COLUMNS`.

    Raises:
        FeatureAdapterError: If a required field is missing or invalid.
    """
    missing = [
        name for name in REQUIRED_TRANSACTION_FIELDS if _get_field(transaction, name) in (None, "")
    ]
    if missing:
        raise FeatureAdapterError(f"missing required transaction fields: {', '.join(missing)}")

    amount = _finite_amount(_get_field(transaction, "amount"))
    timestamp = _parse_timestamp(_get_field(transaction, "transaction_timestamp"))

    vector = np.empty(MODEL_FEATURE_COUNT, dtype=np.float64)
    vector[0] = _seconds_since_midnight(timestamp)
    vector[1 : 1 + len(V_FEATURE_COLUMNS)] = _derive_v_features(transaction)
    vector[-1] = amount

    if not np.isfinite(vector).all():
        raise FeatureAdapterError("derived feature vector contains non-finite values")
    return vector


def transactions_to_feature_matrix(transactions: Sequence[Any]) -> np.ndarray:
    """Convert a sequence of transactions into a `(n, 30)` float64 matrix."""
    rows = [transaction_to_features(transaction) for transaction in transactions]
    if not rows:
        return np.empty((0, MODEL_FEATURE_COUNT), dtype=np.float64)
    return np.vstack(rows)
