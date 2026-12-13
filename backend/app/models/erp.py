"""Browser agent runs on the ERP: one row per draft or submit (SPEC §5)."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models._types import CreatedAt, UuidPk, in_check
from app.models.base import Base

ERP_KINDS = ("timesheet", "requisition")
ERP_ACTIONS = ("draft", "submit")
ERP_STATUSES = ("running", "drafted", "submitted", "failed", "unknown")


class ErpRun(Base):
    __tablename__ = "erp_runs"

    id: Mapped[UuidPk]
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("runs.id", ondelete="SET NULL"), index=True
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    approval_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    kind: Mapped[str] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=text("'running'"))
    draft_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    """On a submit: the draft it sends."""
    consumed_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    """On a draft: the submit that took it (a draft can be sent once)."""
    entry: Mapped[dict[str, Any]] = mapped_column(JSONB)
    """Form values, redacted like audit arguments."""
    entry_sha256: Mapped[str] = mapped_column(Text)
    """Digest of the exact values (`app.erp.entries.entry_sha256`)."""
    steps: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    blocked: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    reference: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    screenshot_path: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[CreatedAt]
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(in_check("kind", ERP_KINDS), name="kind"),
        CheckConstraint(in_check("action", ERP_ACTIONS), name="action"),
        CheckConstraint(in_check("status", ERP_STATUSES), name="status"),
        Index("ix_erp_runs_created_at", "created_at"),
    )
