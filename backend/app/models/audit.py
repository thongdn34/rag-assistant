"""Append-only audit log. No foreign keys: rows must outlive the users/runs they mention."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, Index, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models._types import UuidPk, in_check
from app.models.base import Base

AUDIT_SOURCES = ("api", "mcp")
AUDIT_EVENTS = (
    "login",
    "tool_call",
    "tool_denied",
    "approval",
    "upload",
    "admin_action",
    "budget_block",
)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[UuidPk]
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    source: Mapped[str] = mapped_column(Text)
    user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    role: Mapped[str | None] = mapped_column(Text)
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    event: Mapped[str] = mapped_column(Text, index=True)
    tool: Mapped[str | None] = mapped_column(Text)
    args_redacted: Mapped[Any | None] = mapped_column(JSONB)
    result_hash: Mapped[str | None] = mapped_column(Text)
    detail: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        CheckConstraint(in_check("source", AUDIT_SOURCES), name="source"),
        CheckConstraint(in_check("event", AUDIT_EVENTS), name="event"),
        Index("ix_audit_log_ts", "ts"),
    )
