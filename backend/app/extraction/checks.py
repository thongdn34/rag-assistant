"""Pure post-checks for extracted acceptance records: is each value really in the OCR text?

Matching is diacritic- and case-insensitive (`fold_diacritics`), ignores punctuation and line breaks, and
tolerates OCR noise with a windowed similarity ratio (difflib) for longer values; numbers must match exactly.
"""

import re
from datetime import date
from difflib import SequenceMatcher

from app.core.text import fold_diacritics, nfc
from app.extraction.schema import AcceptanceResult

FUZZY_THRESHOLD = 0.85
_MIN_FUZZY_CHARS = 8
_NON_ALNUM_RE = re.compile(r"[^0-9a-z]+")
_DIGITS_RE = re.compile(r"\d+")
_ISO_RE = re.compile(r"^\s*(\d{4})-(\d{1,2})-(\d{1,2})\s*$")
_DMY_RE = re.compile(r"(?<!\d)(\d{1,2})\s*[/.\-]\s*(\d{1,2})\s*[/.\-]\s*(\d{4})(?!\d)")
_VI_DATE_RE = re.compile(r"ngay\s+(\d{1,2})\s+thang\s+(\d{1,2})\s+nam\s+(\d{4})")

RESULT_LABELS: dict[AcceptanceResult, str] = {
    "dat": "dat",
    "khong_dat": "khong dat",
    "dat_co_dieu_kien": "dat co dieu kien",
}


def normalize(text: str) -> str:
    """Folded (no diacritics, lowercase) text with every non-alphanumeric run collapsed to one space."""
    return _NON_ALNUM_RE.sub(" ", fold_diacritics(nfc(text))).strip()


def fuzzy_contains(haystack: str, needle: str, threshold: float = FUZZY_THRESHOLD) -> bool:
    """Is `needle` (raw text) in `haystack` (already `normalize`d), allowing small OCR differences?"""
    target = normalize(needle)
    if not target:
        return True
    if f" {target} " in f" {haystack} ":
        return True
    if len(target) < _MIN_FUZZY_CHARS:
        return False
    # Numbers must match exactly: "003/BBNT" is not "002/BBNT" however similar the strings are.
    numbers = _DIGITS_RE.findall(target)
    hay_tokens = haystack.split()
    size = len(target.split())
    for width in {max(1, size - 1), size, size + 1}:
        for start in range(0, max(1, len(hay_tokens) - width + 1)):
            window = " ".join(hay_tokens[start : start + width])
            matcher = SequenceMatcher(None, target, window, autojunk=False)
            if (
                matcher.quick_ratio() >= threshold
                and matcher.ratio() >= threshold
                and _DIGITS_RE.findall(window) == numbers
            ):
                return True
    return False


def parse_date(text: str) -> date | None:
    """ISO `YYYY-MM-DD`, `dd/mm/yyyy` (also `.`/`-`) or `ngày d tháng m năm yyyy`; None if unparseable."""
    candidates: list[tuple[int, int, int]] = []
    iso = _ISO_RE.match(text)
    if iso:
        candidates.append((int(iso.group(1)), int(iso.group(2)), int(iso.group(3))))
    folded = fold_diacritics(nfc(text))
    for match in _DMY_RE.finditer(folded):
        candidates.append((int(match.group(3)), int(match.group(2)), int(match.group(1))))
    for match in _VI_DATE_RE.finditer(normalize(text)):
        candidates.append((int(match.group(3)), int(match.group(2)), int(match.group(1))))
    for year, month, day in candidates:
        try:
            return date(year, month, day)
        except ValueError:
            continue
    return None


def date_in_text(value: date, haystack: str) -> bool:
    """Is `value` written in `haystack` (normalized) as d/m/yyyy, `ngày … tháng … năm …` or ISO?"""
    day, month, year = value.day, value.month, value.year
    patterns = (
        rf"(?<!\d)0?{day} 0?{month} {year}(?!\d)",
        rf"ngay 0?{day} thang 0?{month} nam {year}(?!\d)",
        rf"(?<!\d){year} 0?{month} 0?{day}(?!\d)",
    )
    return any(re.search(pattern, haystack) for pattern in patterns)


def result_in_text(result: AcceptanceResult, haystack: str) -> bool:
    """Does the conclusion (`kết luận`) section state `result`? Falls back to the whole text."""
    label = RESULT_LABELS[result]
    marker = haystack.find("ket luan")
    section = haystack[marker : marker + 80] if marker >= 0 else haystack
    padded = f" {section} "
    if result == "dat":
        # "đạt" alone: neither "không đạt" nor "đạt có điều kiện" may be the stated conclusion.
        if marker >= 0:
            words = section.split()[2:6]
            return words[:1] == ["dat"] and words[1:4] != ["co", "dieu", "kien"]
        return " dat " in padded
    return f" {label} " in padded
