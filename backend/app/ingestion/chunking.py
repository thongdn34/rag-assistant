"""Split page text into retrieval chunks that never cross a page boundary (citations cite exact pages).

Sizes are in characters: Vietnamese runs ≈ 3.5–4 characters per bge-m3 token, so ~1,800 characters stay
under ~512 tokens. Lines are the packing unit (pdfium and OCR both emit one line per visual line);
a chunk prefers to end before a paragraph break or a numbered heading once it is reasonably full, and
an over-long line is split at word boundaries. Consecutive chunks of a page overlap by ~200 characters
(whole trailing lines when they fit, else the trailing words).

`Chunk.text` is the page text only (what is stored in `chunks.text`, full-text indexed and shown in
snippets). `embedding_text(title, chunk)` prefixes the document title for the vector only, so every
chunk carries its document context in embedding space without polluting full-text ranks and snippets.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from app.core.text import nfc

CHUNK_CHARS = 1800
OVERLAP_CHARS = 200
MIN_FILL = 0.6
"""A chunk may end early (at a paragraph/heading) once it holds this fraction of `CHUNK_CHARS` and the rest
of the page would not fit in it anyway."""

# "9. Tiêu chí", "5.1.2 Sai lệch", "Bước 1.", "Điều 3", "Chương II", "Phụ lục A", "Bảng 5 –"
_HEADING_RE = re.compile(
    r"^(?:\d+(?:\.\d+)*\.?\s+\S|(?:Bước|Điều|Chương|Mục|Phần|Phụ lục|Bảng)\s+[\dIVXLA-Z]+\b)",
    re.IGNORECASE,
)


class _Page(Protocol):
    @property
    def page_no(self) -> int: ...
    @property
    def text(self) -> str: ...


@dataclass(frozen=True, slots=True)
class Chunk:
    page_no: int
    ord: int
    """0-based position of the chunk in the whole document (unique per document)."""
    text: str


@dataclass(frozen=True, slots=True)
class _Line:
    text: str
    starts_block: bool
    """True when a paragraph break or a heading starts here (a preferred cut point)."""


def _split_long(text: str, limit: int) -> list[str]:
    """Split `text` at spaces into pieces of at most `limit` characters (hard cut for space-free runs)."""
    pieces: list[str] = []
    current = ""
    for word in text.split(" "):
        while len(word) > limit:
            if current:
                pieces.append(current)
                current = ""
            pieces.append(word[:limit])
            word = word[limit:]
        candidate = f"{current} {word}" if current else word
        if len(candidate) > limit:
            pieces.append(current)
            current = word
        else:
            current = candidate
    if current:
        pieces.append(current)
    return pieces


def _lines(text: str, limit: int) -> list[_Line]:
    lines: list[_Line] = []
    for p_index, paragraph in enumerate(re.split(r"\n\s*\n", text)):
        for l_index, raw in enumerate(paragraph.split("\n")):
            line = raw.strip()
            if not line:
                continue
            starts = (l_index == 0 and p_index > 0) or bool(_HEADING_RE.match(line))
            for piece_index, piece in enumerate(_split_long(line, limit)):
                lines.append(_Line(piece, starts and piece_index == 0))
    return lines


def _overlap_tail(lines: Sequence[str], overlap: int) -> list[str]:
    """Trailing whole lines totalling ≤ `overlap` characters; else the trailing words of the last line."""
    if overlap <= 0 or not lines:
        return []
    tail: list[str] = []
    size = 0
    for line in reversed(lines):
        if size + len(line) + 1 > overlap:
            break
        tail.insert(0, line)
        size += len(line) + 1
    if tail:
        return tail
    last = lines[-1]
    cut = last.find(" ", len(last) - overlap)
    return [last[cut + 1 :]] if cut != -1 and cut + 1 < len(last) else []


def split_text(text: str, *, size: int = CHUNK_CHARS, overlap: int = OVERLAP_CHARS) -> list[str]:
    """Chunks of one page's text (each ≤ `size` characters, joined with newlines)."""
    if not 0 <= overlap < size // 2:
        raise ValueError("overlap must be in [0, size/2)")
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    has_new = False  # does `current` hold anything beyond the overlap carried from the previous chunk?

    def flush() -> None:
        nonlocal current, current_len, has_new
        if has_new:
            chunks.append("\n".join(current))
            current = _overlap_tail(current, overlap)
            current_len = sum(len(line) + 1 for line in current)
        has_new = False

    lines = _lines(nfc(text), size - overlap - 1)
    # remaining[i]: characters from line i to the end of the page (to skip pointless early cuts).
    remaining = [0] * (len(lines) + 1)
    for i in range(len(lines) - 1, -1, -1):
        remaining[i] = remaining[i + 1] + len(lines[i].text) + 1
    for i, line in enumerate(lines):
        added = len(line.text) + (1 if current else 0)
        early_cut = line.starts_block and current_len >= size * MIN_FILL and current_len + remaining[i] > size
        if has_new and (current_len + added > size or early_cut):
            flush()
            added = len(line.text) + (1 if current else 0)
            if current_len + added > size:  # overlap + line still too long: drop the overlap
                current, current_len = [], 0
                added = len(line.text)
        current.append(line.text)
        current_len += added
        has_new = True
    if has_new:
        chunks.append("\n".join(current))
    return chunks


def chunk_pages(
    pages: Sequence[_Page], *, size: int = CHUNK_CHARS, overlap: int = OVERLAP_CHARS
) -> list[Chunk]:
    """Chunk every page separately; `ord` runs across the document in page order."""
    result: list[Chunk] = []
    for page in sorted(pages, key=lambda p: p.page_no):
        for text in split_text(page.text, size=size, overlap=overlap):
            result.append(Chunk(page_no=page.page_no, ord=len(result), text=text))
    return result


def embedding_text(title: str, chunk_text: str) -> str:
    """Text sent to the embedder for a chunk: document title, blank line, chunk text."""
    title = nfc(title).strip()
    return f"{title}\n\n{chunk_text}" if title else chunk_text
