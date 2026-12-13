"""Project tables: projects, progress items, RFIs, acceptance records."""

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    Double,
    ForeignKey,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models._types import CreatedAt, UuidPk, in_check
from app.models.base import Base

PROJECT_STATUSES = ("planning", "in_progress", "on_hold", "completed")
RFI_STATUSES = ("open", "answered", "closed")
MEETING_STATUSES = ("processing", "ready", "failed")


class Project(Base):
    __tablename__ = "projects"

    code: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    location: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=text("'planning'"))
    start_date: Mapped[date | None] = mapped_column(Date)
    planned_end: Mapped[date | None] = mapped_column(Date)

    __table_args__ = (CheckConstraint(in_check("status", PROJECT_STATUSES), name="status"),)


class ProgressItem(Base):
    __tablename__ = "progress_items"

    id: Mapped[UuidPk]
    project_code: Mapped[str] = mapped_column(Text, ForeignKey("projects.code", ondelete="CASCADE"))
    wbs: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    planned_pct: Mapped[float] = mapped_column(Double, server_default=text("0"))
    actual_pct: Mapped[float] = mapped_column(Double, server_default=text("0"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint("project_code", "wbs", name="uq_progress_items_project_code_wbs"),
        CheckConstraint("planned_pct BETWEEN 0 AND 100 AND actual_pct BETWEEN 0 AND 100", name="pct_range"),
    )


class Rfi(Base):
    __tablename__ = "rfis"

    id: Mapped[UuidPk]
    project_code: Mapped[str] = mapped_column(Text, ForeignKey("projects.code", ondelete="CASCADE"))
    number: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=text("'open'"))
    raised_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("employees.id", ondelete="SET NULL"), index=True
    )
    due_date: Mapped[date | None] = mapped_column(Date)
    created_by_run: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("runs.id", ondelete="SET NULL"), index=True
    )
    created_at: Mapped[CreatedAt]

    __table_args__ = (
        UniqueConstraint("project_code", "number", name="uq_rfis_project_code_number"),
        CheckConstraint(in_check("status", RFI_STATUSES), name="status"),
    )


class AcceptanceRecord(Base):
    __tablename__ = "acceptance_records"

    id: Mapped[UuidPk]
    project_code: Mapped[str] = mapped_column(
        Text, ForeignKey("projects.code", ondelete="CASCADE"), index=True
    )
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("documents.id", ondelete="SET NULL"), index=True
    )
    data: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    created_at: Mapped[CreatedAt]


class Meeting(Base):
    """A site meeting recording turned into a transcript and minutes. The audio itself is not kept."""

    __tablename__ = "meetings"

    id: Mapped[UuidPk]
    project_code: Mapped[str] = mapped_column(Text, ForeignKey("projects.code", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(Text)
    meeting_date: Mapped[date] = mapped_column(Date)
    filename: Mapped[str] = mapped_column(Text)
    mime: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(Text)
    duration_s: Mapped[float | None] = mapped_column(Double)
    status: Mapped[str] = mapped_column(Text, server_default=text("'processing'"))
    error: Mapped[str | None] = mapped_column(Text)
    transcriber: Mapped[str | None] = mapped_column(Text)
    transcript: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    """`[{start, end, text}]`; text is untrusted."""
    minutes: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    """`app.meetings.schema.Minutes`."""
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    created_at: Mapped[CreatedAt]

    __table_args__ = (
        UniqueConstraint("project_code", "sha256", name="uq_meetings_project_code_sha256"),
        CheckConstraint(in_check("status", MEETING_STATUSES), name="status"),
    )
