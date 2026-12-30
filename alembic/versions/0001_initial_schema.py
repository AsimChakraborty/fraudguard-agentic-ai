"""Initial FraudGuard schema.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0001_initial_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_TYPE = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _prediction_status() -> sa.Enum:
    return sa.Enum(
        "scored",
        "failed",
        name="prediction_status",
        native_enum=False,
        length=32,
    )


def _case_status() -> sa.Enum:
    return sa.Enum(
        "pending_investigation",
        "investigating",
        "pending_human_review",
        "confirmed_fraud",
        "not_fraud",
        "inconclusive",
        "error",
        name="case_status",
        native_enum=False,
        length=32,
    )


def upgrade() -> None:
    op.create_table(
        "transactions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("transaction_id", sa.String(length=64), nullable=False),
        sa.Column("customer_id", sa.String(length=64), nullable=False),
        sa.Column("amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("transaction_timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("merchant_id", sa.String(length=64), nullable=False),
        sa.Column("merchant_category", sa.String(length=64), nullable=False),
        sa.Column("payment_channel", sa.String(length=32), nullable=False),
        sa.Column("country", sa.String(length=2), nullable=False),
        sa.Column("device_id", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_transactions_transaction_id",
        "transactions",
        ["transaction_id"],
        unique=True,
    )
    op.create_index("ix_transactions_customer_id", "transactions", ["customer_id"])
    op.create_index("ix_transactions_merchant_id", "transactions", ["merchant_id"])
    op.create_index(
        "ix_transactions_transaction_timestamp", "transactions", ["transaction_timestamp"]
    )
    op.create_index(
        "ix_transactions_customer_timestamp",
        "transactions",
        ["customer_id", "transaction_timestamp"],
    )

    op.create_table(
        "predictions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "transaction_id",
            sa.String(length=64),
            sa.ForeignKey("transactions.transaction_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("model_name", sa.String(length=64), nullable=False),
        sa.Column("model_version", sa.String(length=32), nullable=False),
        sa.Column("risk_score", sa.Numeric(precision=6, scale=5), nullable=False),
        sa.Column("threshold_version", sa.String(length=32), nullable=False),
        sa.Column("prediction_status", _prediction_status(), nullable=False),
        sa.Column("scored_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "transaction_id",
            "model_name",
            "model_version",
            name="uq_predictions_transaction_model_version",
        ),
    )
    op.create_index("ix_predictions_transaction_id", "predictions", ["transaction_id"])
    op.create_index("ix_predictions_threshold_version", "predictions", ["threshold_version"])
    op.create_index("ix_predictions_scored_at", "predictions", ["scored_at"])

    op.create_table(
        "investigation_cases",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("case_id", sa.String(length=64), nullable=False),
        sa.Column(
            "transaction_id",
            sa.String(length=64),
            sa.ForeignKey("transactions.transaction_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("status", _case_status(), nullable=False),
        sa.Column("assigned_reviewer_id", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("transaction_id", name="uq_investigation_cases_transaction_id"),
    )
    op.create_index(
        "ix_investigation_cases_case_id", "investigation_cases", ["case_id"], unique=True
    )
    op.create_index(
        "ix_investigation_cases_transaction_id", "investigation_cases", ["transaction_id"]
    )
    op.create_index("ix_investigation_cases_status", "investigation_cases", ["status"])
    op.create_index(
        "ix_investigation_cases_status_created",
        "investigation_cases",
        ["status", "created_at"],
    )

    op.create_table(
        "investigation_reports",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "case_id",
            sa.String(length=64),
            sa.ForeignKey("investigation_cases.case_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("agent_run_id", sa.String(length=64), nullable=False),
        sa.Column("prompt_version", sa.String(length=32), nullable=False),
        sa.Column("report_json", JSON_TYPE, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("case_id", "agent_run_id", name="uq_reports_case_agent_run"),
    )
    op.create_index("ix_investigation_reports_case_id", "investigation_reports", ["case_id"])
    op.create_index("ix_reports_case_created", "investigation_reports", ["case_id", "created_at"])

    op.create_table(
        "audit_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "case_id",
            sa.String(length=64),
            sa.ForeignKey("investigation_cases.case_id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "transaction_id",
            sa.String(length=64),
            sa.ForeignKey("transactions.transaction_id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("actor_type", sa.String(length=32), nullable=False),
        sa.Column("actor_id", sa.String(length=64), nullable=True),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("event_metadata", JSON_TYPE, nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index("ix_audit_events_event_type", "audit_events", ["event_type"])
    op.create_index(
        "ix_audit_events_transaction_created",
        "audit_events",
        ["transaction_id", "created_at"],
    )
    op.create_index(
        "ix_audit_events_case_created", "audit_events", ["case_id", "created_at"]
    )
    op.create_index(
        "ix_audit_events_event_type_created",
        "audit_events",
        ["event_type", "created_at"],
    )


def downgrade() -> None:
    op.drop_table("audit_events")
    op.drop_table("investigation_reports")
    op.drop_table("investigation_cases")
    op.drop_table("predictions")
    op.drop_table("transactions")
