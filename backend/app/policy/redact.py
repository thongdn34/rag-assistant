"""Redaction of tool arguments/results before they reach audit rows or step summaries.

Rules (SPEC §6): salary values and phone numbers are never stored. Keys `base_salary_vnd`,
`allowance_vnd`, any key containing `salary` and any key containing `phone` are replaced by
`"[redacted]"`, recursively; phone-number-like substrings inside free text are masked too.
The output is always JSON-serializable (UUIDs, dates, decimals and other objects become strings).
"""

import re
from collections.abc import Iterable, Mapping
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, cast
from uuid import UUID

from pydantic import BaseModel

REDACTED = "[redacted]"

_EXACT_KEYS = frozenset({"base_salary_vnd", "allowance_vnd"})
_KEY_FRAGMENTS = ("salary", "phone")

# Vietnamese phone numbers: 0xxxxxxxxx or +84xxxxxxxxx, optional single spaces/dots/dashes between digits.
# Not preceded/followed by word chars or hyphens, so UUID/hex groups (e.g. "-0412345678ab") never match.
_PHONE_RE = re.compile(r"(?<![\w+-])(?:\+84|0)(?:[ .-]?\d){8,10}(?![\w-])")

JsonValue = dict[str, "JsonValue"] | list["JsonValue"] | str | int | float | bool | None


def is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return lowered in _EXACT_KEYS or any(fragment in lowered for fragment in _KEY_FRAGMENTS)


def redact_text(value: str) -> str:
    return _PHONE_RE.sub(REDACTED, value)


def _redact(value: object) -> JsonValue:
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, BaseModel):
        return _redact(value.model_dump(mode="json"))
    if isinstance(value, Mapping):
        result: dict[str, JsonValue] = {}
        for key, item in cast(Mapping[object, object], value).items():
            key_str = str(key)
            result[key_str] = REDACTED if is_sensitive_key(key_str) else _redact(item)
        return result
    if isinstance(value, list | tuple | set | frozenset):
        return [_redact(item) for item in cast(Iterable[object], value)]
    if isinstance(value, Enum):
        return _redact(value.value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, UUID | Decimal):
        return str(value)
    return redact_text(str(value))


def redact(tool: str | None, value: Any) -> JsonValue:
    """Return a redacted, JSON-serializable copy of `value` (tool args or a tool result).

    `tool` is accepted so tool-specific rules can be added here; today the rules are global.
    """
    del tool
    return _redact(value)
