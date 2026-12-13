"""Browser agent runs on the ERP.

Revision ID: 0007_erp_runs
Revises: 0006_meetings
Create Date: 2026-12-13

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0007_erp_runs"
down_revision: str | Sequence[str] | None = "0006_meetings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _json_list(name: str) -> sa.Column[object]:
    return sa.Column(
        name, postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "erp_runs",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("run_id", sa.UUID(), nullable=True),
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("approval_id", sa.UUID(), nullable=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default=sa.text("'running'"), nullable=False),
        sa.Column("draft_id", sa.UUID(), nullable=True),
        sa.Column("consumed_by", sa.UUID(), nullable=True),
        sa.Column("entry", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("entry_sha256", sa.Text(), nullable=False),
        _json_list("steps"),
        _json_list("blocked"),
        sa.Column("reference", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("screenshot_path", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("kind IN ('timesheet', 'requisition')", name=op.f("ck_erp_runs_kind")),
        sa.CheckConstraint("action IN ('draft', 'submit')", name=op.f("ck_erp_runs_action")),
        sa.CheckConstraint(
            "status IN ('running', 'drafted', 'submitted', 'failed', 'unknown')",
            name=op.f("ck_erp_runs_status"),
        ),
        sa.ForeignKeyConstraint(
            ["run_id"], ["runs.id"], name=op.f("fk_erp_runs_run_id_runs"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_erp_runs_user_id_users"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_erp_runs")),
    )
    op.create_index(op.f("ix_erp_runs_run_id"), "erp_runs", ["run_id"])
    op.create_index(op.f("ix_erp_runs_user_id"), "erp_runs", ["user_id"])
    op.create_index("ix_erp_runs_created_at", "erp_runs", ["created_at"])


def downgrade() -> None:
    op.drop_table("erp_runs")
