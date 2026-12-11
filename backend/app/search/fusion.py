"""Pure ranking helpers for hybrid search: Reciprocal Rank Fusion and query-centred snippets."""

import re
from collections.abc import Hashable, Sequence
from dataclasses import dataclass

from app.core.text import fold_diacritics, nfc, words

RRF_K = 60
SNIPPET_CHARS = 300
_WS_RE = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class Fused[K: Hashable]:
    key: K
    score: float
    ranks: tuple[int | None, ...]
    """1-based rank of `key` in each input ranking (None when absent)."""


def rrf_fuse[K: Hashable](rankings: Sequence[Sequence[K]], *, k: int = RRF_K) -> list[Fused[K]]:
    """Reciprocal Rank Fusion: score(d) = Σ 1 / (k + rank_i(d)) over the rankings that contain d.

    Ties are broken by the best single rank, then by first appearance (rankings in order), so the
    output is deterministic. Duplicate keys inside one ranking count at their first position.
    """
    ranks: dict[K, list[int | None]] = {}
    first_seen: dict[K, int] = {}
    seen_counter = 0
    for list_index, ranking in enumerate(rankings):
        for position, key in enumerate(ranking, start=1):
            if key not in ranks:
                ranks[key] = [None] * len(rankings)
                first_seen[key] = seen_counter
                seen_counter += 1
            if ranks[key][list_index] is None:
                ranks[key][list_index] = position

    fused = [
        Fused(key, sum(1.0 / (k + r) for r in key_ranks if r is not None), tuple(key_ranks))
        for key, key_ranks in ranks.items()
    ]
    fused.sort(key=lambda f: (-f.score, min(r for r in f.ranks if r is not None), first_seen[f.key]))
    return fused


def query_terms(query: str) -> list[str]:
    """Distinct diacritic-free lowercase query words (as matched by the `simple` + unaccent full text)."""
    return list(dict.fromkeys(words(fold_diacritics(nfc(query)))))


def make_snippet(text: str, query: str, *, width: int = SNIPPET_CHARS) -> str:
    """~`width` characters of `text` around the densest cluster of query terms (accent-insensitive).

    Cut at word boundaries, `…` marks truncation, whitespace is collapsed to single spaces.
    """
    text = nfc(text)
    if len(text) <= width:
        return " ".join(text.split())
    folded = fold_diacritics(text)  # same length as `text`, so positions map 1:1
    hits: list[tuple[int, str]] = []
    for term in query_terms(query):
        hits.extend((m.start(), term) for m in re.finditer(rf"(?<!\w){re.escape(term)}(?!\w)", folded))
    hits.sort()

    start = 0
    if hits:
        best_score = -1
        lead = width // 5
        for position, _ in hits:
            candidate = max(0, min(position - lead, len(text) - width))
            window = [term for pos, term in hits if candidate <= pos < candidate + width]
            score = len(set(window)) * 100 + len(window)
            if score > best_score:
                best_score, start = score, candidate

    end = min(len(text), start + width)
    if start > 0 and not text[start - 1].isspace():
        nxt = _WS_RE.search(text, start, start + 40)
        start = nxt.end() if nxt else start
    if end < len(text) and not text[end].isspace():
        prev = [m.start() for m in _WS_RE.finditer(text, max(start, end - 40), end)]
        end = prev[-1] if prev else end
    body = " ".join(text[start:end].split())
    return f"{'…' if start > 0 else ''}{body}{'…' if end < len(text) else ''}"
