"""Unicode helpers shared by ingestion, embeddings and search (Vietnamese-aware, pure)."""

import math
import re
import unicodedata
from typing import Any, cast

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f﻿￾￿]")
_SPACES_RE = re.compile(r"[ \t  -​  　]+")
_HYPHEN_BREAK_RE = re.compile(r"(?<=[^\W\d_])[-‐­]\n(?=[^\W\d_])")
_MANY_NEWLINES_RE = re.compile(r"\n{3,}")
_WORD_RE = re.compile(r"[^\W_]+(?:[.,][0-9]+)*", re.UNICODE)
_UNSTORABLE_RE = re.compile(r"[\x00\ud800-\udfff]")
MAX_JSON_DEPTH = 32
"""Far more than any request body or tool argument of ours nests."""


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def storable(value: Any, depth: int = 0) -> Any:
    """`value` (a string, or JSON-like data) as the database can take it.

    NUL characters and lone surrogates are removed from strings: Postgres stores no NUL, and a surrogate (JSON
    can spell one, `"\\ud800"`) cannot be encoded as UTF-8. Lists and objects nested more than
    `MAX_JSON_DEPTH` deep become None, so that neither this walk nor a later one runs out of stack. NaN and
    infinity become None too: Python's parser accepts them, but no JSON answer can repeat them.
    """
    if isinstance(value, str):
        return _UNSTORABLE_RE.sub("", value)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if not isinstance(value, dict | list | tuple):
        return value
    if depth >= MAX_JSON_DEPTH:
        return None
    if isinstance(value, dict):
        items = cast(dict[Any, Any], value).items()
        return {storable(k, depth + 1): storable(v, depth + 1) for k, v in items}
    return [storable(item, depth + 1) for item in cast(list[Any], value)]


def one_line(text: str) -> str:
    """For a name shown on one line (a title): line breaks and tabs become spaces, other control characters
    are dropped."""
    spaced = re.sub(r"[\t\r\n]+", " ", nfc(text))
    return "".join(ch for ch in spaced if unicodedata.category(ch) not in ("Cc", "Cs")).strip()


def tidy_text(text: str) -> str:
    """NFC-normalize and tidy extracted text.

    Line endings become `\\n`, control characters are dropped, runs of spaces collapse, each line is
    stripped, a word hyphenated across a line end is joined (only when the next line starts with a lowercase
    letter, so codes like `MHC-\\nA` keep their hyphen), and blank-line runs collapse to one blank line
    (paragraph boundary).
    """
    text = nfc(text).replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROL_RE.sub("", text)
    lines = [_SPACES_RE.sub(" ", line).strip() for line in text.split("\n")]
    text = "\n".join(lines)
    text = _HYPHEN_BREAK_RE.sub(lambda m: "" if m.string[m.end()].islower() else m.group(0), text)
    text = text.replace("\u00ad", "")
    return _MANY_NEWLINES_RE.sub("\n\n", text).strip()


def fold_char(ch: str) -> str:
    """Lowercase base letter of one character without diacritics (`Ệ` → `e`, `đ` → `d`).

    Always one character in, one character out.
    """
    lowered = ch.lower()
    if lowered == "đ":
        return "d"
    decomposed = unicodedata.normalize("NFD", lowered)
    base = decomposed[0] if decomposed else lowered
    return base if len(base) == 1 else lowered[:1]


def fold_diacritics(text: str) -> str:
    """Lowercase, diacritic-free copy of NFC `text` with the **same length** (positions map 1:1)."""
    return "".join(fold_char(ch) for ch in text)


def words(text: str) -> list[str]:
    """Lowercased NFC word tokens (letters/digits; decimals like `12,5` stay one token)."""
    return _WORD_RE.findall(nfc(text).lower())
