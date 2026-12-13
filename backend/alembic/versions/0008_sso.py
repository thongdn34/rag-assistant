"""SSO: directory identity on users and server-side web sessions.

Revision ID: 0008_sso
Revises: 0007_erp_runs
Create Date: 2026-12-14

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0008_sso"
down_revision: str | Sequence[str] | None = "0007_erp_runs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("external_issuer", sa.Text(), nullable=True))
    op.add_column("users", sa.Column("external_id", sa.Text(), nullable=True))
    for name in ("disabled_at", "last_login_at", "directory_synced_at"):
        op.add_column("users", sa.Column(name, sa.DateTime(timezone=True), nullable=True))
    op.create_unique_constraint(
        op.f("uq_users_external_issuer"), "users", ["external_issuer", "external_id"]
    )
    op.create_check_constraint(
        op.f("ck_users_external_identity"), "users", "(external_issuer IS NULL) = (external_id IS NULL)"
    )
    op.create_table(
        "auth_sessions",
        sa.Column("token_hash", sa.Text(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_auth_sessions_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("token_hash", name=op.f("pk_auth_sessions")),
    )
    op.create_index(op.f("ix_auth_sessions_user_id"), "auth_sessions", ["user_id"])


def downgrade() -> None:
    op.drop_table("auth_sessions")
    op.drop_constraint(op.f("ck_users_external_identity"), "users", type_="check")
    op.drop_constraint(op.f("uq_users_external_issuer"), "users", type_="unique")
    for name in ("directory_synced_at", "last_login_at", "disabled_at", "external_id", "external_issuer"):
        op.drop_column("users", name)
