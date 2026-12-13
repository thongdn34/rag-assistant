"""documents.sha256 is unique per access scope, so uploads never reveal a copy in another scope.

Revision ID: 0004_sha256_scope
Revises: 0003_run_events
Create Date: 2026-12-13

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004_sha256_scope"
down_revision: str | Sequence[str] | None = "0003_run_events"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint(op.f("uq_documents_sha256"), "documents", type_="unique")
    op.create_index(op.f("ix_documents_sha256"), "documents", ["sha256"])
    op.create_unique_constraint(
        "uq_documents_sha256_scope",
        "documents",
        ["sha256", "acl_group", "project_code"],
        postgresql_nulls_not_distinct=True,
    )


def downgrade() -> None:
    """Fails if two scopes hold the same file; delete the extra copies first."""
    op.drop_constraint("uq_documents_sha256_scope", "documents", type_="unique")
    op.drop_index(op.f("ix_documents_sha256"), table_name="documents")
    op.create_unique_constraint(op.f("uq_documents_sha256"), "documents", ["sha256"])
