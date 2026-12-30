from datetime import UTC, datetime

import numpy as np
import pytest

from app.services.feature_adapter import (
    FEATURE_ADAPTER_VERSION,
    MODEL_FEATURE_COLUMNS,
    MODEL_FEATURE_COUNT,
    FeatureAdapterError,
    transaction_to_features,
    transactions_to_feature_matrix,
)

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


def test_adapter_version_is_recorded():
    assert FEATURE_ADAPTER_VERSION == "1.0"


def test_feature_columns_match_model_schema_order():
    assert len(MODEL_FEATURE_COLUMNS) == MODEL_FEATURE_COUNT == 30
    assert MODEL_FEATURE_COLUMNS[0] == "Time"
    assert MODEL_FEATURE_COLUMNS[1:29] == tuple(f"V{i}" for i in range(1, 29))
    assert MODEL_FEATURE_COLUMNS[-1] == "Amount"


def test_adapter_outputs_30_finite_floats():
    features = transaction_to_features(BASE_TXN)
    assert features.shape == (MODEL_FEATURE_COUNT,)
    assert features.dtype == np.float64
    assert np.isfinite(features).all()


def test_amount_and_time_positions_are_mapped():
    features = transaction_to_features(BASE_TXN)
    assert features[0] == 8 * 3600  # 08:00:00 -> seconds since midnight
    assert features[-1] == 4500.00


def test_adapter_is_deterministic_and_transaction_sensitive():
    first = transaction_to_features(BASE_TXN)
    second = transaction_to_features(dict(BASE_TXN))
    changed = transaction_to_features({**BASE_TXN, "device_id": "device_demo_99"})

    assert np.array_equal(first, second)
    assert not np.array_equal(first[1:29], changed[1:29])


def test_adapter_accepts_datetime_and_object_records():
    txn = {**BASE_TXN, "transaction_timestamp": datetime(2026, 12, 24, 8, 0, 0, tzinfo=UTC)}

    class TxnObject:
        def __init__(self, data: dict) -> None:
            self.__dict__.update(data)

    from_mapping = transaction_to_features(txn)
    from_object = transaction_to_features(TxnObject(txn))
    assert np.array_equal(from_mapping, from_object)


def test_batch_matrix_shape_and_empty_input():
    matrix = transactions_to_feature_matrix([BASE_TXN, {**BASE_TXN, "transaction_id": "txn_2"}])
    assert matrix.shape == (2, MODEL_FEATURE_COUNT)
    assert transactions_to_feature_matrix([]).shape == (0, MODEL_FEATURE_COUNT)


@pytest.mark.parametrize(
    "field",
    [
        "transaction_id",
        "customer_id",
        "amount",
        "transaction_timestamp",
        "merchant_id",
        "merchant_category",
        "payment_channel",
        "country",
        "device_id",
    ],
)
def test_adapter_rejects_missing_required_field(field: str):
    txn = {**BASE_TXN}
    del txn[field]
    with pytest.raises(FeatureAdapterError, match="missing required"):
        transaction_to_features(txn)


@pytest.mark.parametrize("bad_amount", [float("nan"), float("inf"), -float("inf"), "not-a-number"])
def test_adapter_rejects_invalid_amount(bad_amount: object):
    with pytest.raises(FeatureAdapterError):
        transaction_to_features({**BASE_TXN, "amount": bad_amount})


@pytest.mark.parametrize("bad_timestamp", ["", "not-a-date", None, 12345])
def test_adapter_rejects_invalid_timestamp(bad_timestamp: object):
    with pytest.raises(FeatureAdapterError):
        transaction_to_features({**BASE_TXN, "transaction_timestamp": bad_timestamp})
