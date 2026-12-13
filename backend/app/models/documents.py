"""Document tables: documents, rendered pages, search chunks (vector + full text)."""

import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Computed,
    Double,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
)
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models._types import CreatedAt, UuidPk, embedding_type, in_check
from app.models.base import Base

ACL_GROUPS = ("all-staff", "project-MHC-A", "project-MHC-B", "hr-confidential")
DOCUMENT_STATUSES = ("pending", "processing", "ready", "failed")

# Full-text expression; `immutable_unaccent` is created by the first migration (unaccent is not IMMUTABLE).
CHUNK_TSV_EXPRESSION = "to_tsvector('simple'::regconfig, immutable_unaccent(text))"


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[UuidPk]
    title: Mapped[str] = mapped_column(Text)
    filename: Mapped[str] = mapped_column(Text)
    mime: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str | None] = mapped_column(Text, index=True)
    """Hex sha256 of the original file; ingestion is idempotent on it within one access scope."""
    project_code: Mapped[str | None] = mapped_column(
        Text, ForeignKey("projects.code", ondelete="SET NULL"), index=True
    )
    doc_type: Mapped[str] = mapped_column(Text)
    acl_group: Mapped[str] = mapped_column(Text, index=True)
    page_count: Mapped[int] = mapped_column(Integer, server_default=sql_text("0"))
    ocr_used: Mapped[bool] = mapped_column(Boolean, server_default=sql_text("false"))
    status: Mapped[str] = mapped_column(Text, server_default=sql_text("'pending'"))
    error: Mapped[str | None] = mapped_column(Text)
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    created_at: Mapped[CreatedAt]

    __table_args__ = (
        CheckConstraint(in_check("acl_group", ACL_GROUPS), name="acl_group"),
        CheckConstraint(in_check("status", DOCUMENT_STATUSES), name="status"),
        UniqueConstraint(
            "sha256",
            "acl_group",
            "project_code",
            name="uq_documents_sha256_scope",
            postgresql_nulls_not_distinct=True,
        ),
    )


class DocumentPage(Base):
    __tablename__ = "document_pages"

    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True
    )
    page_no: Mapped[int] = mapped_column(Integer, primary_key=True)
    text: Mapped[str] = mapped_column(Text, server_default=sql_text("''"))
    ocr_confidence: Mapped[float | None] = mapped_column(Double)
    image_path: Mapped[str | None] = mapped_column(Text)


class Chunk(Base):
    __tablename__ = "chunks"

    id: Mapped[UuidPk]
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("documents.id", ondelete="CASCADE")
    )
    page_no: Mapped[int] = mapped_column(Integer)
    ord: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(embedding_type())
    tsv: Mapped[str] = mapped_column(TSVECTOR, Computed(CHUNK_TSV_EXPRESSION, persisted=True))

    __table_args__ = (
        UniqueConstraint("document_id", "ord", name="uq_chunks_document_id_ord"),
        Index(
            "ix_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index("ix_chunks_tsv_gin", "tsv", postgresql_using="gin"),
    )
