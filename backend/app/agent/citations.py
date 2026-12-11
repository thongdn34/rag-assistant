"""Citation tags in answers: parse, check against the run's document hits, rewrite to numbered markers.

The model cites passages as `[doc:<uuid>#p<n>]` (the `cite` attribute of `<untrusted_document>` fences);
a bracket may hold several refs (`[doc:a#p1, doc:b#p2]`). Only refs returned by this run's docs tools
are valid. The final answer replaces valid refs with `[1]`, `[2]`, … in order of first appearance and
drops invalid ones; the ordered citation list is `[{n, document_id, title, page, snippet}]`.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

_GROUP_RE = re.compile(r"(?P<ws>[ \t]*)\[\s*doc:[^\[\]\n]*\]")
_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_REF_RE = re.compile(rf"doc:(?P<doc>{_UUID})#p(?P<page>\d+)")
_REPEATED_MARKER_RE = re.compile(r"(\[\d+\])(?:\s*\1)+")
SNIPPET_CHARS = 240


@dataclass(frozen=True, slots=True)
class Hit:
    document_id: str
    title: str
    page: int
    snippet: str

    @property
    def key(self) -> str:
        return cite_key(self.document_id, self.page)

    def as_dict(self) -> dict[str, Any]:
        return {
            "document_id": self.document_id,
            "title": self.title,
            "page": self.page,
            "snippet": self.snippet,
        }


def cite_key(document_id: str, page: int) -> str:
    """Normalized ref `doc:<lowercase uuid>#p<n>` (also the tag text inside the brackets)."""
    return f"doc:{document_id.lower()}#p{page}"


def hit_from_dict(value: Mapping[str, Any]) -> Hit:
    return Hit(
        document_id=str(value["document_id"]),
        title=str(value.get("title") or ""),
        page=int(value["page"]),
        snippet=str(value.get("snippet") or ""),
    )


@dataclass(frozen=True, slots=True)
class CitationCheck:
    valid: list[str]
    """Valid refs (normalized keys) in order of first appearance, deduplicated."""
    invalid: list[str]
    """Bracket groups that are malformed or reference passages not in the hits (as written)."""

    def needs_repair(self, has_hits: bool) -> bool:
        return bool(self.invalid) or (has_hits and not self.valid)


def _refs(group: str) -> list[str]:
    return [cite_key(m["doc"], int(m["page"])) for m in _REF_RE.finditer(group)]


def check_citations(text: str, hits: Mapping[str, Any]) -> CitationCheck:
    valid: list[str] = []
    invalid: list[str] = []
    for match in _GROUP_RE.finditer(text):
        group = match.group(0).strip()
        refs = _refs(group)
        bad = not refs or any(ref not in hits for ref in refs)
        if bad:
            invalid.append(group)
        for ref in refs:
            if ref in hits and ref not in valid:
                valid.append(ref)
    return CitationCheck(valid=valid, invalid=invalid)


def rewrite_citations(text: str, hits: Mapping[str, Hit]) -> tuple[str, list[dict[str, Any]]]:
    """Replace valid refs with `[n]` markers (order of first appearance), drop invalid ones.

    Returns the rewritten text and `[{n, document_id, title, page, snippet}]` ordered by `n`.
    """
    numbers: dict[str, int] = {}

    def _replace(match: re.Match[str]) -> str:
        markers: list[str] = []
        for ref in _refs(match.group(0)):
            if ref not in hits:
                continue
            number = numbers.setdefault(ref, len(numbers) + 1)
            marker = f"[{number}]"
            if marker not in markers:
                markers.append(marker)
        return (match.group("ws") + "".join(markers)) if markers else ""

    rewritten = _GROUP_RE.sub(_replace, text)
    rewritten = _REPEATED_MARKER_RE.sub(r"\1", rewritten).strip()
    citations = [
        {"n": n, **hits[ref].as_dict()} for ref, n in sorted(numbers.items(), key=lambda item: item[1])
    ]
    return rewritten, citations


def snippet_of(text: str, limit: int = SNIPPET_CHARS) -> str:
    """One-line snippet of a page/passage body."""
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"
