"""SQLAlchemy ORM models for FraudGuard (spec §12)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.enums import CaseStatus, PredictionStatus
from app.db.base import Base

JsonType = JSON().with_variant(JSONB(), "postgresql")


def _enum_type(enum_cls: type) -> Enum:
    """Store Python StrEnums as portable VARCHAR + CHECK columns using their values."""
    return Enum(
        enum_cls,
        native_enum=False,
        length=32,
        validate_strings=True,
        values_callable=lambda members: [member.value for member in members],
    )


class Transaction(Base):
    """A submitted transaction record (FR-01)."""

    __tablename__ = "transactions"
    __table_args__ = (
        Index("ix_transactions_customer_timestamp", "customer_id", "transaction_timestamp"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    transaction_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    customer_id: Mapped[str] = mapped_column(String(64), index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(3))
    transaction_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    merchant_id: Mapped[str] = mapped_column(String(64), index=True)
    merchant_category: Mapped[str] = mapped_column(String(64))
    payment_channel: Mapped[str] = mapped_column(String(32))
    country: Mapped[str] = mapped_column(String(2))
    device_id: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    predictions: Mapped[list[Prediction]] = relationship(back_populates="transaction")
    cases: Mapped[list[InvestigationCase]] = relationship(back_populates="transaction")


class Prediction(Base):
    """A stored model scoring output for a transaction (FR-02)."""

    __tablename__ = "predictions"
    __table_args__ = (
        UniqueConstraint(
            "transaction_id",
            "model_name",
            "model_version",
            name="uq_predictions_transaction_model_version",
        ),
        Index("ix_predictions_scored_at", "scored_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    transaction_id: Mapped[str] = mapped_column(
        ForeignKey("transactions.transaction_id", ondelete="CASCADE"), index=True
    )
    model_name: Mapped[str] = mapped_column(String(64))
    model_version: Mapped[str] = mapped_column(String(32))
    risk_score: Mapped[Decimal] = mapped_column(Numeric(6, 5))
    threshold_version: Mapped[str] = mapped_column(String(32), index=True)
    prediction_status: Mapped[PredictionStatus] = mapped_column(
        _enum_type(PredictionStatus), default=PredictionStatus.SCORED
    )
    scored_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    transaction: Mapped[Transaction] = relationship(back_populates="predictions")


class InvestigationCase(Base):
    """Workflow case created for a high-risk transaction (FR-07)."""

    __tablename__ = "investigation_cases"
    __table_args__ = (
        UniqueConstraint("transaction_id", name="uq_investigation_cases_transaction_id"),
        Index("ix_investigation_cases_status_created", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    transaction_id: Mapped[str] = mapped_column(
        ForeignKey("transactions.transaction_id", ondelete="CASCADE"), index=True
    )
    status: Mapped[CaseStatus] = mapped_column(
        _enum_type(CaseStatus), default=CaseStatus.PENDING_INVESTIGATION, index=True
    )
    assigned_reviewer_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    review_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    transaction: Mapped[Transaction] = relationship(back_populates="cases")
    reports: Mapped[list[InvestigationReport]] = relationship(back_populates="case")


class InvestigationReport(Base):
    """A structured agent-generated investigation report (FR-04)."""

    __tablename__ = "investigation_reports"
    __table_args__ = (
        UniqueConstraint("case_id", "agent_run_id", name="uq_reports_case_agent_run"),
        Index("ix_reports_case_created", "case_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[str] = mapped_column(
        ForeignKey("investigation_cases.case_id", ondelete="CASCADE"), index=True
    )
    agent_run_id: Mapped[str] = mapped_column(String(64))
    prompt_version: Mapped[str] = mapped_column(String(32))
    report_json: Mapped[dict[str, Any]] = mapped_column(JsonType)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    case: Mapped[InvestigationCase] = relationship(back_populates="reports")


class InvestigationAgentState(Base):
    """Resumable per-case investigation graph checkpoint (FR-04)."""

    __tablename__ = "investigation_agent_states"

    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[str] = mapped_column(
        ForeignKey("investigation_cases.case_id", ondelete="CASCADE"),
        unique=True,
        index=True,
    )
    agent_run_id: Mapped[str] = mapped_column(String(64), index=True)
    prompt_version: Mapped[str] = mapped_column(String(32))
    state_json: Mapped[dict[str, Any]] = mapped_column(JsonType)
    step_count: Mapped[int] = mapped_column(default=0)
    state_status: Mapped[str] = mapped_column(String(32), default="in_progress")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class AuditEvent(Base):
    """An auditable action or processing event (FR-08)."""

    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_events_transaction_created", "transaction_id", "created_at"),
        Index("ix_audit_events_case_created", "case_id", "created_at"),
        Index("ix_audit_events_event_type_created", "event_type", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[str | None] = mapped_column(
        ForeignKey("investigation_cases.case_id", ondelete="SET NULL"), nullable=True
    )
    transaction_id: Mapped[str | None] = mapped_column(
        ForeignKey("transactions.transaction_id", ondelete="SET NULL"), nullable=True
    )
    actor_type: Mapped[str] = mapped_column(String(32))
    actor_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    event_type: Mapped[str] = mapped_column(String(64), index=True)
    event_metadata: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
