"""Approvals whose write has run, so that one approval writes at most once.

Revision ID: 0010_used_approvals
Revises: 0009_skill_evals
Create Date: 2026-12-14

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0010_used_approvals"
down_revision: str | Sequence[str] | None = "0009_skill_evals"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "used_approvals",
        sa.Column("approval_id", sa.UUID(), nullable=False),
        sa.Column("tool", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("approval_id", name=op.f("pk_used_approvals")),
    )


def downgrade() -> None:
    op.drop_table("used_approvals")
