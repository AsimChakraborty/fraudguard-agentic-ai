from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.schemas.transaction import PaymentChannel, TransactionCreate

VALID = {
    "transaction_id": "txn_demo_1001",
    "customer_id": "customer_demo_101",
    "amount": "4500.00",
    "currency": "USD",
    "transaction_timestamp": "2026-12-24T08:00:00Z",
    "merchant_id": "merchant_demo_22",
    "merchant_category": "electronics",
    "payment_channel": "online",
    "country": "US",
    "device_id": "device_demo_77",
}


def test_valid_transaction_parses():
    txn = TransactionCreate.model_validate(VALID)
    assert txn.transaction_id == "txn_demo_1001"
    assert txn.amount == Decimal("4500.00")
    assert txn.payment_channel is PaymentChannel.ONLINE
    assert txn.transaction_timestamp.tzinfo is not None
    assert txn.transaction_timestamp.utcoffset().total_seconds() == 0


def test_naive_timestamp_is_interpreted_as_utc():
    payload = {**VALID, "transaction_timestamp": "2026-12-24T08:00:00"}
    txn = TransactionCreate.model_validate(payload)
    assert txn.transaction_timestamp.utcoffset().total_seconds() == 0
    assert txn.transaction_timestamp.hour == 8


def test_extra_field_is_rejected():
    with pytest.raises(ValidationError):
        TransactionCreate.model_validate({**VALID, "card_number": "4111111111111111"})


@pytest.mark.parametrize(
    "field",
    [
        "transaction_id",
        "customer_id",
        "amount",
        "currency",
        "transaction_timestamp",
        "merchant_id",
        "merchant_category",
        "payment_channel",
        "country",
        "device_id",
    ],
)
def test_missing_required_field_is_rejected(field: str):
    payload = {**VALID}
    del payload[field]
    with pytest.raises(ValidationError):
        TransactionCreate.model_validate(payload)


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("amount", 0),
        ("amount", -10),
        ("amount", "4500.123"),
        ("amount", "not-a-number"),
        ("currency", "usd"),
        ("currency", "USDT"),
        ("country", "usa"),
        ("payment_channel", "crypto"),
        ("transaction_timestamp", "not-a-date"),
        ("transaction_id", ""),
        ("transaction_id", "bad id with spaces"),
        ("device_id", "x" * 65),
    ],
)
def test_invalid_field_values_are_rejected(field: str, bad_value: object):
    with pytest.raises(ValidationError):
        TransactionCreate.model_validate({**VALID, field: bad_value})
