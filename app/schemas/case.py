"""Pydantic schemas for investigation case review endpoints (FR-07)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.enums import CaseStatus

ReviewOutcome = Literal["confirmed_fraud", "not_fraud", "inconclusive"]


class CaseRead(BaseModel):
    """Case metadata returned by case read and review endpoints."""

    model_config = ConfigDict(from_attributes=True)

    case_id: str
    transaction_id: str
    status: CaseStatus
    assigned_reviewer_id: str | None = None
    reviewed_at: datetime | None = None
    review_notes: str | None = None
    created_at: datetime
    updated_at: datetime

    @field_validator("status", mode="before")
    @classmethod
    def _status_to_value(cls, value: Any) -> Any:
        return value.value if hasattr(value, "value") else value


class CaseListResponse(BaseModel):
    """Bounded, paginated case list."""

    items: list[CaseRead]
    total: int
    limit: int
    offset: int


class CaseReviewRequest(BaseModel):
    """Human reviewer's final outcome for a case awaiting review."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    outcome: ReviewOutcome
    review_notes: str | None = Field(default=None, max_length=2000)

    @field_validator("review_notes")
    @classmethod
    def _empty_notes_to_none(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return value.strip()


class ReportRead(BaseModel):
    """Stored investigation report with its provenance metadata."""

    model_config = ConfigDict(from_attributes=True)

    case_id: str
    agent_run_id: str
    prompt_version: str
    report_json: dict[str, Any]
    created_at: datetime
