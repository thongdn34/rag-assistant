"""Query helpers."""

from collections.abc import Iterable
from typing import Any

from sqlalchemy import ColumnElement, any_, bindparam
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import InstrumentedAttribute


def among(column: InstrumentedAttribute[Any], values: Iterable[Any]) -> ColumnElement[bool]:
    """`column = ANY(:values)`, one parameter however long the list is. `column.in_(values)` binds one per
    value, and asyncpg refuses more than 32767: use this for a list that grows with the data."""
    return column == any_(bindparam(None, list(values), type_=ARRAY(column.type)))
