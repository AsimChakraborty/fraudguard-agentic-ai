"""Human review fields on investigation cases.

Revision ID: 0003_case_review_fields
Revises: 0002_investigation_agent_state
Create Date: 2026-12-29
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0003_case_review_fields"
down_revision: str | None = "0002_investigation_agent_state"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "investigation_cases",
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "investigation_cases",
        sa.Column("review_notes", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("investigation_cases", "review_notes")
    op.drop_column("investigation_cases", "reviewed_at")
