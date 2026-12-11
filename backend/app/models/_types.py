"""Shared column helpers for the models (UUID PKs, timestamps, string arrays, vectors)."""

import uuid
from datetime import datetime
from typing import Annotated

from pgvector.sqlalchemy import Vector
from sqlalchemy import DateTime, Text, func, text
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import mapped_column

EMBEDDING_DIM = 1024
"""Dimension of every embedding column (bge-m3). Changing it needs a migration."""

UuidPk = Annotated[
    uuid.UUID,
    mapped_column(UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")),
]
CreatedAt = Annotated[
    datetime,
    mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now()),
]


def text_array() -> ARRAY[str]:
    return ARRAY(Text)


def embedding_type() -> Vector:
    return Vector(EMBEDDING_DIM)


def in_check(column: str, values: tuple[str, ...]) -> str:
    """SQL for a CHECK constraint restricting a text column to `values`."""
    quoted = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({quoted})"
