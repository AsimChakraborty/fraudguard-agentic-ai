"""Read-only transaction, customer history, aggregate, and behavior tools (FR-05)."""

from __future__ import annotations

import math
from collections import Counter
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from agents.tools.base import Tool, ToolNotFoundError, ToolPermissionError
from agents.tools.context import ToolContext
from app.db.models import Transaction
from app.schemas.transaction import ID_PATTERN

_BASELINE_ROW_LIMIT = 1_000


def _normalize_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return _normalize_utc(value).isoformat()


def _money(value: Any) -> float | None:
    if value is None:
        return None
    return round(float(value), 2)


def _ratio(value: Any, digits: int = 4) -> float | None:
    if value is None:
        return None
    return round(float(value), digits)


def transaction_to_dict(transaction: Transaction) -> dict[str, Any]:
    """Serialize a stored transaction to a bounded, JSON-safe mapping."""
    return {
        "transaction_id": transaction.transaction_id,
        "customer_id": transaction.customer_id,
        "amount": _money(transaction.amount),
        "currency": transaction.currency,
        "transaction_timestamp": _iso(transaction.transaction_timestamp),
        "merchant_id": transaction.merchant_id,
        "merchant_category": transaction.merchant_category,
        "payment_channel": transaction.payment_channel,
        "country": transaction.country,
        "device_id": transaction.device_id,
        "created_at": _iso(transaction.created_at),
    }


def _check_customer_scope(ctx: ToolContext, customer_id: str) -> None:
    if ctx.allowed_customer_id is not None and customer_id != ctx.allowed_customer_id:
        raise ToolPermissionError("customer is outside the investigation case scope")


def _check_transaction_scope(ctx: ToolContext, transaction: Transaction) -> None:
    if (
        ctx.allowed_customer_id is not None
        and transaction.customer_id != ctx.allowed_customer_id
    ):
        raise ToolPermissionError("transaction is outside the investigation case scope")


class GetTransactionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    transaction_id: str = Field(min_length=1, max_length=64, pattern=ID_PATTERN)


class GetTransactionTool(Tool[GetTransactionInput]):
    """Fetch one transaction's details by identifier."""

    name = "get_transaction"
    input_model = GetTransactionInput

    def run(self, payload: GetTransactionInput, ctx: ToolContext) -> dict[str, Any]:
        transaction = ctx.db.scalar(
            select(Transaction).where(Transaction.transaction_id == payload.transaction_id)
        )
        if transaction is None:
            raise ToolNotFoundError(f"transaction not found: {payload.transaction_id}")
        _check_transaction_scope(ctx, transaction)
        return transaction_to_dict(transaction)


class GetCustomerHistoryInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    customer_id: str = Field(min_length=1, max_length=64, pattern=ID_PATTERN)
    time_window_hours: int = Field(default=720, ge=1, le=8_760)
    limit: int = Field(default=25, ge=1, le=50)


class GetCustomerHistoryTool(Tool[GetCustomerHistoryInput]):
    """Return a bounded window of a customer's other transactions."""

    name = "get_customer_history"
    input_model = GetCustomerHistoryInput

    def run(self, payload: GetCustomerHistoryInput, ctx: ToolContext) -> dict[str, Any]:
        _check_customer_scope(ctx, payload.customer_id)
        anchor = _normalize_utc(ctx.reference_timestamp or datetime.now(UTC))
        start = anchor - timedelta(hours=payload.time_window_hours)
        limit = max(1, min(payload.limit, ctx.max_results, 50))

        conditions = [
            Transaction.customer_id == payload.customer_id,
            Transaction.transaction_timestamp >= start,
            Transaction.transaction_timestamp <= anchor,
        ]
        if ctx.excluded_transaction_id is not None:
            conditions.append(Transaction.transaction_id != ctx.excluded_transaction_id)

        total = ctx.db.scalar(
            select(func.count()).select_from(Transaction).where(*conditions)
        )
        rows = list(
            ctx.db.scalars(
                select(Transaction)
                .where(*conditions)
                .order_by(Transaction.transaction_timestamp.desc(), Transaction.id.desc())
                .limit(limit)
            ).all()
        )
        total_count = int(total or 0)
        return {
            "customer_id": payload.customer_id,
            "window_hours": payload.time_window_hours,
            "window_start": _iso(start),
            "window_end": _iso(anchor),
            "excluded_transaction_id": ctx.excluded_transaction_id,
            "total_count": total_count,
            "returned_count": len(rows),
            "truncated": total_count > len(rows),
            "transactions": [transaction_to_dict(row) for row in rows],
            "evidence_ref": f"history:{payload.customer_id}",
        }


class GetCustomerAggregatesInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    customer_id: str = Field(min_length=1, max_length=64, pattern=ID_PATTERN)


class GetCustomerAggregatesTool(Tool[GetCustomerAggregatesInput]):
    """Compute deterministic customer-level aggregate statistics."""

    name = "get_customer_aggregates"
    input_model = GetCustomerAggregatesInput

    def run(self, payload: GetCustomerAggregatesInput, ctx: ToolContext) -> dict[str, Any]:
        _check_customer_scope(ctx, payload.customer_id)
        total_count = int(
            ctx.db.scalar(
                select(func.count())
                .select_from(Transaction)
                .where(Transaction.customer_id == payload.customer_id)
            )
            or 0
        )
        baseline_conditions = [Transaction.customer_id == payload.customer_id]
        if ctx.excluded_transaction_id is not None:
            baseline_conditions.append(
                Transaction.transaction_id != ctx.excluded_transaction_id
            )
        baseline_rows = list(
            ctx.db.scalars(
                select(Transaction)
                .where(*baseline_conditions)
                .order_by(Transaction.transaction_timestamp.desc(), Transaction.id.desc())
                .limit(_BASELINE_ROW_LIMIT + 1)
            ).all()
        )
        truncated = len(baseline_rows) > _BASELINE_ROW_LIMIT
        baseline_rows = baseline_rows[:_BASELINE_ROW_LIMIT]
        amounts = [float(row.amount) for row in baseline_rows]
        channels = dict(sorted(Counter(row.payment_channel for row in baseline_rows).items()))
        timestamps = [_normalize_utc(row.transaction_timestamp) for row in baseline_rows]
        return {
            "customer_id": payload.customer_id,
            "total_transactions": total_count,
            "baseline_transactions": len(baseline_rows),
            "baseline_truncated": truncated,
            "total_amount": _money(sum(amounts)) if amounts else None,
            "average_amount": _money(sum(amounts) / len(amounts)) if amounts else None,
            "median_amount": _money(median(amounts)) if amounts else None,
            "min_amount": _money(min(amounts)) if amounts else None,
            "max_amount": _money(max(amounts)) if amounts else None,
            "distinct_merchants": len({row.merchant_id for row in baseline_rows}),
            "distinct_countries": len({row.country for row in baseline_rows}),
            "distinct_devices": len({row.device_id for row in baseline_rows}),
            "distinct_categories": len({row.merchant_category for row in baseline_rows}),
            "channel_counts": channels,
            "first_transaction_at": _iso(min(timestamps)) if timestamps else None,
            "last_transaction_at": _iso(max(timestamps)) if timestamps else None,
            "evidence_ref": f"aggregate:{payload.customer_id}",
        }


class CompareTransactionBehaviorInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    transaction_id: str = Field(min_length=1, max_length=64, pattern=ID_PATTERN)


class CompareTransactionBehaviorTool(Tool[CompareTransactionBehaviorInput]):
    """Deterministically compare a transaction with the customer's baseline."""

    name = "compare_transaction_behavior"
    input_model = CompareTransactionBehaviorInput

    def run(
        self, payload: CompareTransactionBehaviorInput, ctx: ToolContext
    ) -> dict[str, Any]:
        transaction = ctx.db.scalar(
            select(Transaction).where(Transaction.transaction_id == payload.transaction_id)
        )
        if transaction is None:
            raise ToolNotFoundError(f"transaction not found: {payload.transaction_id}")
        _check_transaction_scope(ctx, transaction)

        baseline_rows = list(
            ctx.db.scalars(
                select(Transaction)
                .where(
                    Transaction.customer_id == transaction.customer_id,
                    Transaction.transaction_id != transaction.transaction_id,
                )
                .order_by(Transaction.transaction_timestamp.desc(), Transaction.id.desc())
                .limit(_BASELINE_ROW_LIMIT + 1)
            ).all()
        )
        truncated = len(baseline_rows) > _BASELINE_ROW_LIMIT
        baseline_rows = baseline_rows[:_BASELINE_ROW_LIMIT]
        target_amount = float(transaction.amount)
        baseline_count = len(baseline_rows)
        result: dict[str, Any] = {
            "transaction_id": transaction.transaction_id,
            "customer_id": transaction.customer_id,
            "evidence_ref": f"comparison:{transaction.transaction_id}",
            "baseline_transactions": baseline_count,
            "baseline_truncated": truncated,
            "target_amount": _money(target_amount),
            "baseline_average_amount": None,
            "baseline_median_amount": None,
            "baseline_max_amount": None,
            "amount_to_average_ratio": None,
            "amount_z_score": None,
            "exceeds_baseline_max": None,
            "new_merchant": None,
            "new_country": None,
            "new_device": None,
            "new_category": None,
            "new_payment_channel": None,
            "insufficient_baseline": baseline_count == 0,
            "deviations": [],
        }
        if baseline_count == 0:
            result["deviations"] = [
                "No prior customer transactions available for behavioral comparison."
            ]
            return result

        amounts = [float(row.amount) for row in baseline_rows]
        average = sum(amounts) / baseline_count
        variance = sum((value - average) ** 2 for value in amounts) / baseline_count
        std_dev = math.sqrt(variance)
        baseline_max = max(amounts)
        ratio = target_amount / average if average > 0 else None
        z_score = (target_amount - average) / std_dev if std_dev > 0 else None
        exceeds_max = target_amount > baseline_max
        new_merchant = transaction.merchant_id not in {row.merchant_id for row in baseline_rows}
        new_country = transaction.country not in {row.country for row in baseline_rows}
        new_device = transaction.device_id not in {row.device_id for row in baseline_rows}
        new_category = transaction.merchant_category not in {
            row.merchant_category for row in baseline_rows
        }
        new_channel = transaction.payment_channel not in {
            row.payment_channel for row in baseline_rows
        }

        deviations: list[str] = []
        if exceeds_max:
            deviations.append(
                f"Target amount {_money(target_amount)} exceeds baseline maximum "
                f"{_money(baseline_max)}."
            )
        if new_merchant:
            deviations.append("Merchant has not appeared in the customer's baseline history.")
        if new_country:
            deviations.append("Transaction country has not appeared in the baseline history.")
        if new_device:
            deviations.append("Device has not appeared in the customer's baseline history.")
        if new_category:
            deviations.append("Merchant category has not appeared in the baseline history.")
        if new_channel:
            deviations.append("Payment channel has not appeared in the baseline history.")
        if not deviations:
            deviations.append(
                "No material behavioral differences detected in deterministic comparison."
            )

        result.update(
            {
                "baseline_average_amount": _money(average),
                "baseline_median_amount": _money(median(amounts)),
                "baseline_max_amount": _money(baseline_max),
                "amount_to_average_ratio": _ratio(ratio),
                "amount_z_score": _ratio(z_score),
                "exceeds_baseline_max": exceeds_max,
                "new_merchant": new_merchant,
                "new_country": new_country,
                "new_device": new_device,
                "new_category": new_category,
                "new_payment_channel": new_channel,
                "deviations": deviations,
            }
        )
        return result
