"""Daily model token usage, and the `access_denied` audit event.

Revision ID: 0005_usage_access
Revises: 0004_sha256_scope
Create Date: 2026-12-13

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0005_usage_access"
down_revision: str | Sequence[str] | None = "0004_sha256_scope"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BEFORE = "'login', 'tool_call', 'tool_denied', 'approval', 'upload', 'admin_action', 'budget_block'"


def upgrade() -> None:
    op.create_table(
        "llm_usage",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("tokens", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.PrimaryKeyConstraint("day", name=op.f("pk_llm_usage")),
    )
    _replace_event_check(f"{_BEFORE}, 'access_denied'")


def downgrade() -> None:
    op.execute("DELETE FROM audit_log WHERE event = 'access_denied'")
    _replace_event_check(_BEFORE)
    op.drop_table("llm_usage")


def _replace_event_check(events: str) -> None:
    op.drop_constraint(op.f("ck_audit_log_event"), "audit_log", type_="check")
    op.create_check_constraint(op.f("ck_audit_log_event"), "audit_log", f"event IN ({events})")
