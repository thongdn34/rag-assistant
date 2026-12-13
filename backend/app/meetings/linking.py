"""Deterministic links from what was said in a meeting to employees, RFIs and dates. Pure: no DB.

Nothing here trusts the model: a name, number or date must be in the transcript, and a link is made only
when exactly one record fits.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from app.core.text import fold_diacritics, nfc
from app.extraction.checks import normalize, parse_date
from app.meetings.schema import EmployeeRef, RfiRef

AMBIGUOUS_NAME = "Có nhiều nhân viên trùng tên này; chưa gán người phụ trách."
UNKNOWN_NAME = "Không tìm thấy người này trong danh bạ nhân viên."
UNKNOWN_RFI = "Biên bản nhắc RFI số {number} nhưng dự án không có RFI này."

# Forms of address said before a name ("anh Bảo", "kỹ sư Mai"), diacritics folded.
_HONORIFICS = frozenset({"anh", "chi", "ong", "ba", "em", "co", "chu", "bac", "ban", "ky", "su", "ks"})

_NUMBER_WORDS = {
    "mot": 1,
    "hai": 2,
    "ba": 3,
    "bon": 4,
    "nam": 5,
    "sau": 6,
    "bay": 7,
    "tam": 8,
    "chin": 9,
    "muoi": 10,
}
_WORDS = "|".join(_NUMBER_WORDS)
_RFI_RE = re.compile(
    rf"\b(?:rfi|yeu cau lam ro) (?:(?:so )?(\d{{1,4}})\b|so ({_WORDS})\b(?! (?:{_WORDS})\b))"
)

# Words of an RFI title that say nothing about its subject.
_TITLE_STOPWORDS = frozenset(
    """lam ro xac nhan de xuat yeu cau ve va cho cua tai so voi cac thi cong du an thay doi chi
    tiet""".split()  # noqa: SIM905
)
_TITLE_MIN_SHARED = 4
_TITLE_MIN_SCORE = 0.6

_DAY_MONTH_RE = re.compile(r"\b(\d{1,2}) thang (\d{1,2})\b")
_SLASH_RE = re.compile(r"(?<![\d/])(\d{1,2})\s*/\s*(\d{1,2})(?![\d/])")


@dataclass(frozen=True, slots=True)
class Person:
    code: str
    full_name: str
    title: str


@dataclass(frozen=True, slots=True)
class OpenRfi:
    number: int
    title: str
    status: str


def said(phrase: str, transcript: str) -> bool:
    """Is `phrase` in `transcript` (already `normalize`d), ignoring case, diacritics and punctuation?"""
    target = normalize(phrase)
    return bool(target) and f" {target} " in f" {transcript} "


def _name_words(value: str) -> list[str]:
    return re.findall(r"\w+", nfc(value).casefold())


def match_person(owner: str, people: Sequence[Person]) -> tuple[EmployeeRef | None, str | None]:
    """The only employee whose name ends with the spoken name, else (None, why)."""
    words = _name_words(owner)
    while len(words) > 1 and fold_diacritics(words[0]) in _HONORIFICS:
        words = words[1:]
    if not words:
        return None, None
    # Diacritics first ("Hà" is not "Hạ"); without them only as a fallback for transcription slips.
    for fold in (False, True):
        key = [fold_diacritics(w) for w in words] if fold else words
        found: list[Person] = []
        for person in people:
            name = _name_words(person.full_name)
            if fold:
                name = [fold_diacritics(w) for w in name]
            if name[-len(key) :] == key:
                found.append(person)
        if len(found) == 1:
            person = found[0]
            return EmployeeRef(code=person.code, full_name=person.full_name, title=person.title), None
        if found:
            return None, AMBIGUOUS_NAME
    return None, UNKNOWN_NAME


def rfi_numbers(text: str) -> list[int]:
    """RFI numbers named in `text` ("RFI số 2", "RFI-02", "yêu cầu làm rõ số hai")."""
    found = [
        int(digits) if digits else _NUMBER_WORDS[word] for digits, word in _RFI_RE.findall(normalize(text))
    ]
    return list(dict.fromkeys(found))


def _by_title(text: str, rfis: Sequence[OpenRfi]) -> OpenRfi | None:
    words = set(normalize(text).split())
    scored: list[tuple[float, OpenRfi]] = []
    for rfi in rfis:
        subject = set(normalize(rfi.title).split()) - _TITLE_STOPWORDS
        shared = subject & words
        if rfi.status == "open" and len(shared) >= _TITLE_MIN_SHARED:
            score = len(shared) / len(subject)
            if score >= _TITLE_MIN_SCORE:
                scored.append((score, rfi))
    return scored[0][1] if len(scored) == 1 else None


def match_rfis(text: str, rfis: Sequence[OpenRfi]) -> tuple[list[RfiRef], list[str]]:
    """RFIs of the project that `text` is about: by number when it names one, else by an open title."""
    numbers = rfi_numbers(text)
    if numbers:
        by_number = {rfi.number: rfi for rfi in rfis}
        refs = [
            RfiRef(number=n, title=by_number[n].title, status=by_number[n].status, match="number")
            for n in numbers
            if n in by_number
        ]
        return refs, [UNKNOWN_RFI.format(number=n) for n in numbers if n not in by_number]
    rfi = _by_title(text, rfis)
    if rfi is None:
        return [], []
    return [RfiRef(number=rfi.number, title=rfi.title, status=rfi.status, match="title")], []


def resolve_due(due_text: str, meeting_date: date) -> date | None:
    """The date of a spoken deadline; without a year, the meeting's (or the next one around New Year)."""
    full = parse_date(due_text)
    if full is not None:
        return full
    found = _DAY_MONTH_RE.search(normalize(due_text)) or _SLASH_RE.search(due_text)
    if found is None:
        return None
    day, month = int(found.group(1)), int(found.group(2))
    try:
        value = date(meeting_date.year, month, day)
        if value < meeting_date - timedelta(days=60):
            value = date(meeting_date.year + 1, month, day)
    except (ValueError, OverflowError):  # no such day, or past the end of the calendar
        return None
    return value
