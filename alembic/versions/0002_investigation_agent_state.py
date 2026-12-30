"""Resumable per-case investigation agent state.

Revision ID: 0002_investigation_agent_state
Revises: 0001_initial_schema
Create Date: 2026-12-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0002_investigation_agent_state"
down_revision: str | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_TYPE = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "investigation_agent_states",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "case_id",
            sa.String(length=64),
            sa.ForeignKey("investigation_cases.case_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("agent_run_id", sa.String(length=64), nullable=False),
        sa.Column("prompt_version", sa.String(length=32), nullable=False),
        sa.Column("state_json", JSON_TYPE, nullable=False),
        sa.Column("step_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "state_status",
            sa.String(length=32),
            nullable=False,
            server_default="in_progress",
        ),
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
        sa.UniqueConstraint("case_id", name="uq_investigation_agent_states_case_id"),
    )
    op.create_index(
        "ix_investigation_agent_states_case_id",
        "investigation_agent_states",
        ["case_id"],
    )
    op.create_index(
        "ix_investigation_agent_states_agent_run_id",
        "investigation_agent_states",
        ["agent_run_id"],
    )


def downgrade() -> None:
    op.drop_table("investigation_agent_states")
