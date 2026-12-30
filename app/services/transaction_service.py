"""Transaction submission and retrieval business logic."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import Prediction, Transaction
from app.schemas.transaction import TransactionCreate


class DuplicateTransactionConflictError(Exception):
    """Raised when a transaction_id is resubmitted with different field values."""


@dataclass(frozen=True, slots=True)
class SubmissionResult:
    """Outcome of submitting a transaction."""

    transaction: Transaction
    created: bool


def _normalize_timestamp(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _payload_matches(existing: Transaction, payload: TransactionCreate) -> bool:
    return (
        existing.customer_id == payload.customer_id
        and Decimal(existing.amount) == payload.amount
        and existing.currency == payload.currency
        and _normalize_timestamp(existing.transaction_timestamp)
        == _normalize_timestamp(payload.transaction_timestamp)
        and existing.merchant_id == payload.merchant_id
        and existing.merchant_category == payload.merchant_category
        and existing.payment_channel == payload.payment_channel.value
        and existing.country == payload.country
        and existing.device_id == payload.device_id
    )


def get_transaction(db: Session, transaction_id: str) -> Transaction | None:
    """Return the stored transaction for `transaction_id`, or None."""
    return db.scalar(select(Transaction).where(Transaction.transaction_id == transaction_id))


def get_prediction(db: Session, transaction_id: str) -> Prediction | None:
    """Return the stored prediction for `transaction_id`, or None.

    When multiple model versions exist for the transaction, the most recent is returned.
    """
    return db.scalar(
        select(Prediction)
        .where(Prediction.transaction_id == transaction_id)
        .order_by(Prediction.scored_at.desc(), Prediction.id.desc())
        .limit(1)
    )


def get_prediction_for_model(
    db: Session, transaction_id: str, model_name: str, model_version: str
) -> Prediction | None:
    """Return the prediction stored for a specific transaction and model version."""
    return db.scalar(
        select(Prediction).where(
            Prediction.transaction_id == transaction_id,
            Prediction.model_name == model_name,
            Prediction.model_version == model_version,
        )
    )


def _resolve_existing(existing: Transaction, payload: TransactionCreate) -> SubmissionResult:
    if not _payload_matches(existing, payload):
        raise DuplicateTransactionConflictError(payload.transaction_id)
    return SubmissionResult(transaction=existing, created=False)


def submit_transaction(db: Session, payload: TransactionCreate) -> SubmissionResult:
    """Persist a transaction idempotently.

    Returns the existing record with `created=False` when an identical
    transaction was already stored. Raises `DuplicateTransactionConflictError`
    when the same `transaction_id` arrives with different field values.

    Relies on the unique constraint on `transactions.transaction_id` to remain
    correct under concurrent duplicate submissions.
    """
    existing = get_transaction(db, payload.transaction_id)
    if existing is not None:
        return _resolve_existing(existing, payload)

    record = Transaction(
        transaction_id=payload.transaction_id,
        customer_id=payload.customer_id,
        amount=payload.amount,
        currency=payload.currency,
        transaction_timestamp=payload.transaction_timestamp,
        merchant_id=payload.merchant_id,
        merchant_category=payload.merchant_category,
        payment_channel=payload.payment_channel.value,
        country=payload.country,
        device_id=payload.device_id,
    )
    db.add(record)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = get_transaction(db, payload.transaction_id)
        if existing is None:
            raise
        return _resolve_existing(existing, payload)

    db.refresh(record)
    return SubmissionResult(transaction=record, created=True)
