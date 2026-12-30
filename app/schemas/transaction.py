"""Pydantic request/response schemas for transaction endpoints (FR-01)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$"


class PaymentChannel(StrEnum):
    """Supported payment channels."""

    ONLINE = "online"
    POS = "pos"
    ATM = "atm"
    WALLET = "wallet"


class TransactionCreate(BaseModel):
    """Validated transaction submission payload."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    transaction_id: str = Field(min_length=1, max_length=64, pattern=ID_PATTERN)
    customer_id: str = Field(min_length=1, max_length=64, pattern=ID_PATTERN)
    amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    transaction_timestamp: datetime
    merchant_id: str = Field(min_length=1, max_length=64, pattern=ID_PATTERN)
    merchant_category: str = Field(min_length=1, max_length=64)
    payment_channel: PaymentChannel
    country: str = Field(pattern=r"^[A-Z]{2}$")
    device_id: str = Field(min_length=1, max_length=64, pattern=ID_PATTERN)

    @field_validator("transaction_timestamp")
    @classmethod
    def _require_aware_utc(cls, value: datetime) -> datetime:
        """Interpret naive timestamps as UTC and normalize aware ones to UTC."""
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


class TransactionRead(BaseModel):
    """Stored transaction representation returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    transaction_id: str
    customer_id: str
    amount: Decimal
    currency: str
    transaction_timestamp: datetime
    merchant_id: str
    merchant_category: str
    payment_channel: str
    country: str
    device_id: str
    created_at: datetime


class TransactionSubmitResponse(BaseModel):
    """Response returned when a transaction is accepted or deduplicated."""

    transaction_id: str
    status: str
    message: str


class PredictionRead(BaseModel):
    """Stored model prediction representation returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    transaction_id: str
    model_name: str
    model_version: str
    risk_score: float = Field(ge=0.0, le=1.0)
    threshold_version: str
    prediction_status: str
    scored_at: datetime

    @field_validator("prediction_status", mode="before")
    @classmethod
    def _status_to_string(cls, value: Any) -> str:
        return value.value if hasattr(value, "value") else str(value)
