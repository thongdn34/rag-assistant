"""Deterministic clause segmentation and pairing (no model involved).

A clause starts at a line `Điều N. <title>` and ends at the next one, or at a signature or annex block.
Each clause keeps its text per page so every excerpt can be cited. Pairing is by title, then by similar
text, never by number alone: dropping or inserting a clause renumbers the ones after it. The heading line
is compared too (a short clause can be written entirely in it).

Lines repeated at the top or bottom of every page are left out of the clauses; `running_lines` returns
them, so the comparison can list the ones the template does not have.
"""

import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Literal

from app.core.text import fold_diacritics

Status = Literal["same", "changed", "missing", "added"]

_HEADING_RE = re.compile(r"^Điều\s+(?P<number>\d{1,3})\s*[.:]\s*(?P<title>\S.{0,150})$", re.IGNORECASE)
_END_RE = re.compile(r"^(ĐẠI DIỆN|PHỤ LỤC)\b")
_PAGE_NO_RE = re.compile(r"^(Trang\s+)?\d+\s*/\s*\d+$")
_BARE_NUMBER_RE = re.compile(r"^[-–\s]*\d{1,4}[-–\s]*$")
_PAGE_WORD_RE = re.compile(r"\b(Trang|Page)\s+\d+(\s*/\s*\d+)?$", re.IGNORECASE)
PAGE_NUMBER_KEY = "#"
_FIGURE_RE = re.compile(r"\d+(?:[.,]\d+)*\s*%?")
_EDGE_LINES = 3
TITLE_SIMILARITY = 0.8
BODY_SIMILARITY = 0.6


@dataclass(frozen=True, slots=True)
class Part:
    page: int
    text: str


@dataclass(frozen=True, slots=True)
class Clause:
    number: int
    title: str
    parts: tuple[Part, ...]
    """The clause text (heading line included on the first page), one entry per page."""

    @property
    def page(self) -> int:
        return self.parts[0].page

    @property
    def body(self) -> str:
        """Comparable text: no heading, no sub-clause numbers, single spaces."""
        lines = [line for part in self.parts for line in part.text.splitlines()][1:]
        # Only this clause's own numbering: a wrapped line can start with an amount ("500.000.000 đồng").
        own_number = re.compile(rf"^{self.number}(\.\d{{1,2}})+\.?\s+")
        return " ".join(" ".join(own_number.sub("", line) for line in lines).split())

    @property
    def content(self) -> str:
        """Heading text and body: everything the clause says, without its number."""
        return f"{self.title} {self.body}".strip()


@dataclass(frozen=True, slots=True)
class Pair:
    status: Status
    template: Clause | None
    contract: Clause | None


def _lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


def _edges(count: int) -> set[int]:
    """Positions of the lines at the top or bottom of a page."""
    return set(range(min(_EDGE_LINES, count))) | set(range(max(count - _EDGE_LINES, 0), count))


def _edge_key(line: str) -> str:
    """What makes two edge lines "the same": every digit counts, except in a page number."""
    if _PAGE_NO_RE.match(line) or _BARE_NUMBER_RE.match(line):
        return PAGE_NUMBER_KEY
    return _PAGE_WORD_RE.sub(r"\1 #", line)


def running_lines(pages: Sequence[tuple[int, str]]) -> dict[str, str]:
    """Running headers and footers, `{key: first occurrence}`: lines at the top or bottom of every page."""
    if len(pages) < 2:
        return {}
    counts: Counter[str] = Counter()
    first: dict[str, str] = {}
    for _, text in pages:
        lines = _lines(text)
        keys = {_edge_key(lines[i]): lines[i] for i in sorted(_edges(len(lines)), reverse=True)}
        counts.update(keys.keys())
        for key, line in keys.items():
            first.setdefault(key, line)
    return {key: first[key] for key, count in counts.items() if count == len(pages)}


def segment(pages: Sequence[tuple[int, str]]) -> list[Clause]:
    """Split `[(page_no, text)]` into clauses; text before the first heading is ignored."""
    running = running_lines(pages)

    clauses: list[Clause] = []
    head: tuple[int, str] | None = None
    parts: list[tuple[int, list[str]]] = []

    def close() -> None:
        nonlocal head
        if head is not None:
            number, title = head
            clauses.append(Clause(number, title, tuple(Part(p, "\n".join(ls)) for p, ls in parts)))
        head = None
        parts.clear()

    for page_no, text in pages:
        lines = _lines(text)
        edges = _edges(len(lines))
        for index, line in enumerate(lines):
            if index in edges and (_PAGE_NO_RE.match(line) or _edge_key(line) in running):
                continue
            heading = _HEADING_RE.match(line)
            if heading:
                close()
                head = (int(heading["number"]), heading["title"].strip())
            elif _END_RE.match(line):
                close()
                continue
            if head is None:
                continue
            if not parts or parts[-1][0] != page_no:
                parts.append((page_no, []))
            parts[-1][1].append(line)
    close()
    return clauses


def _key(text: str) -> str:
    return " ".join(fold_diacritics(text).lower().split())


def _similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def _heading(title: str) -> str:
    return " ".join(title.casefold().split()).rstrip(" .:")


def figures(text: str) -> Counter[str]:
    """Every number (with its percent sign) in a clause."""
    return Counter(re.sub(r"\s+", "", found) for found in _FIGURE_RE.findall(text))


def pair_clauses(template: Sequence[Clause], contract: Sequence[Clause]) -> list[Pair]:
    """One pair per clause, template order first and added clauses last."""
    matched: dict[int, int] = {}
    free = set(range(len(contract)))

    def take(score_of: Callable[[Clause, Clause], float], threshold: float) -> None:
        scored = sorted(
            (
                (-score_of(t, contract[j]), i, j)
                for i, t in enumerate(template)
                if i not in matched
                for j in free
            ),
        )
        for negative, i, j in scored:
            if -negative >= threshold and i not in matched and j in free:
                matched[i] = j
                free.discard(j)

    take(lambda t, c: 1.0 if _key(t.title) == _key(c.title) else 0.0, 1.0)
    take(lambda t, c: _similarity(_key(t.title), _key(c.title)), TITLE_SIMILARITY)
    # Two empty bodies are "identical" to SequenceMatcher: then the headings have to be alike too.
    take(
        lambda t, c: (
            _similarity(_key(t.body), _key(c.body))
            if t.body and c.body
            else _similarity(_key(t.content), _key(c.content))
        ),
        BODY_SIMILARITY,
    )

    pairs: list[Pair] = []
    for i, clause in enumerate(template):
        j = matched.get(i)
        if j is None:
            pairs.append(Pair("missing", clause, None))
        else:
            other = contract[j]
            same = _heading(clause.title) == _heading(other.title) and clause.body == other.body
            status: Status = "same" if same else "changed"
            pairs.append(Pair(status, clause, other))
    pairs.extend(Pair("added", None, contract[j]) for j in sorted(free))
    return pairs
