"""Learning-loop tables: skills, experiences, feedback."""

import uuid

from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models._types import CreatedAt, UuidPk, embedding_type, in_check, text_array
from app.models.base import Base

REVIEW_STATUSES = ("draft", "approved", "rejected", "retired")
EXPERIENCE_POLARITIES = ("do", "avoid")
FEEDBACK_RATINGS = ("up", "down")


class Skill(Base):
    __tablename__ = "skills"

    id: Mapped[UuidPk]
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    when_to_use: Mapped[str] = mapped_column(Text)
    steps_md: Mapped[str] = mapped_column(Text)
    tools: Mapped[list[str]] = mapped_column(text_array(), server_default=text("'{}'"))
    department_scope: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=text("'draft'"), index=True)
    version: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("skills.id", ondelete="SET NULL"), index=True
    )
    embedding: Mapped[list[float] | None] = mapped_column(embedding_type())
    usage_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    success_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    created_from_run: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("runs.id", ondelete="SET NULL"), index=True
    )
    approved_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    created_at: Mapped[CreatedAt]

    __table_args__ = (
        CheckConstraint(in_check("status", REVIEW_STATUSES), name="status"),
        Index(
            "ix_skills_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )


class Experience(Base):
    __tablename__ = "experiences"

    id: Mapped[UuidPk]
    trigger: Mapped[str] = mapped_column(Text)
    lesson: Mapped[str] = mapped_column(Text)
    polarity: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=text("'draft'"), index=True)
    embedding: Mapped[list[float] | None] = mapped_column(embedding_type())
    source_run: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("runs.id", ondelete="SET NULL"), index=True
    )
    created_at: Mapped[CreatedAt]

    __table_args__ = (
        CheckConstraint(in_check("polarity", EXPERIENCE_POLARITIES), name="polarity"),
        CheckConstraint(in_check("status", REVIEW_STATUSES), name="status"),
        Index(
            "ix_experiences_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )


class Feedback(Base):
    __tablename__ = "feedback"

    id: Mapped[UuidPk]
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("runs.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    rating: Mapped[str] = mapped_column(Text)
    comment: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[CreatedAt]

    __table_args__ = (
        UniqueConstraint("run_id", "user_id", name="uq_feedback_run_id_user_id"),
        CheckConstraint(in_check("rating", FEEDBACK_RATINGS), name="rating"),
    )
