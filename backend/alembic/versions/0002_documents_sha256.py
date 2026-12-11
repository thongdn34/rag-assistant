"""documents.sha256 (unique content hash) for idempotent ingestion.

Revision ID: 0002_documents_sha256
Revises: 0001_initial
Create Date: 2026-12-11

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0002_documents_sha256'
down_revision: Union[str, Sequence[str], None] = '0001_initial'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('documents', sa.Column('sha256', sa.Text(), nullable=True))
    op.create_unique_constraint(op.f('uq_documents_sha256'), 'documents', ['sha256'])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f('uq_documents_sha256'), 'documents', type_='unique')
    op.drop_column('documents', 'sha256')
