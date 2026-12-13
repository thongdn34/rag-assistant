"""Replay results of skills (the approval gate).

Revision ID: 0009_skill_evals
Revises: 0007_erp_runs
Create Date: 2026-12-14

The number 0008 is reserved for the SSO migration (task 31). Whoever adds `0008_sso` gives it
`down_revision = "0007_erp_runs"` and changes the one here to "0008_sso"; alembic refuses two heads.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0009_skill_evals"
down_revision: str | Sequence[str] | None = "0007_erp_runs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "skill_evals",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("skill_id", sa.UUID(), nullable=False),
        sa.Column("content_sha256", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column(
            "cases",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["skill_id"], ["skills.id"], name=op.f("fk_skill_evals_skill_id_skills"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_skill_evals")),
    )
    op.create_index(op.f("ix_skill_evals_skill_id"), "skill_evals", ["skill_id"])


def downgrade() -> None:
    op.drop_table("skill_evals")
