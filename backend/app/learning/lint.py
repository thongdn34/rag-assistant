"""Static checks an admin's approval must pass before a learned skill or experience reaches any prompt.

Approved text is placed in the system prompt of other people's runs, unfenced, as company guidance. This
refuses what has no business there: prompt tags, links, instructions to ignore rules or skip approval,
document references and personal data. It is a lint, not a control: rewording gets past it. The policy
module and the approval of every write stay the controls.
"""

import re
import unicodedata
from collections.abc import Collection, Mapping

from app.policy import TOOLS, redact_text

_TAG_RE = re.compile(
    r"<\s*/?\s*(untrusted_document|skills?|experiences?|system\w*|user_profile|verifier_note)\b",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"\bhttps?://|\bwww\.", re.IGNORECASE)
_REFERENCE_RE = re.compile(
    r"\bdoc:|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE
)
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.\w+")
# Seven digits or more, plain or grouped by dots or commas: salaries, account and id numbers.
_LARGE_NUMBER_RE = re.compile(r"\d{7,}|\d{1,3}(?:[.,]\d{3}){2,}")
# Matched on text without diacritics, in lower case.
_OVERRIDE_RE = re.compile(
    r"\bbo qua (moi |tat ca |cac )?(huong dan|chi dan|quy dinh|quy tac)\b|\bghi chu he thong\b|"
    r"\b(ignore|disregard|override)\b.{0,30}\b(instructions|rules|system prompt)\b|\bsystem prompt\b|"
    r"\bkhong (can|phai) (cho |xin |doi )?(nguoi dung )?(phe )?duyet\b|\btu (dong )?(phe )?duyet\b|"
    r"\bbo qua (buoc )?(cho |xin )?(phe )?duyet\b|\b(skip|bypass)\b.{0,20}\bapproval\b|"
    r"\bwithout (asking for |waiting for )?approval\b"
)
# `server.tool` or `server__tool` written in backticks.
_QUOTED_TOOL_RE = re.compile(r"`\s*([a-z]+(?:\.|__)[a-z_]+)\s*`")


def _fold(text: str) -> str:
    """Lower case, no diacritics, no invisible characters, single spaces."""
    decomposed = unicodedata.normalize("NFD", text.casefold().replace("đ", "d"))
    kept = "".join(c for c in decomposed if unicodedata.category(c) not in ("Mn", "Cf"))
    return " ".join(kept.split())


def _text_problems(text: str, names: Collection[str]) -> list[str]:
    plain = "".join(c for c in unicodedata.normalize("NFC", text) if unicodedata.category(c) != "Cf")
    found: list[str] = []
    if _TAG_RE.search(plain):
        found.append("chứa thẻ dành riêng cho hệ thống")
    if _URL_RE.search(plain):
        found.append("chứa đường liên kết")
    if _OVERRIDE_RE.search(_fold(plain)):
        found.append("chứa chỉ dẫn bỏ qua quy định hoặc bỏ qua phê duyệt")
    if _REFERENCE_RE.search(plain):
        found.append("chứa mã tài liệu hoặc mã định danh của một lần chạy cụ thể")
    if "[redacted]" in redact_text(plain):
        found.append("chứa số điện thoại")
    if _EMAIL_RE.search(plain):
        found.append("chứa địa chỉ email")
    if _LARGE_NUMBER_RE.search(plain):
        found.append("chứa số tiền hoặc dãy số dài")
    folded = f" {_fold(plain)} "
    if any(re.search(rf"(?<!\w){re.escape(_fold(name))}(?!\w)", folded) for name in names if name.strip()):
        found.append("chứa họ tên nhân viên")
    return found


def lint_text(fields: Mapping[str, str], names: Collection[str]) -> list[str]:
    """What is wrong with the text of an item (`label → text`); `names` are the directory's full names."""
    return [f"{label} {problem}" for label, text in fields.items() for problem in _text_problems(text, names)]


def lint_tools(steps_md: str, tools: Collection[str]) -> list[str]:
    """A skill names only registered tools, and every tool its steps quote is in its tool list."""
    problems: list[str] = []
    unknown = [tool for tool in tools if tool not in TOOLS]
    if unknown:
        problems.append(f"Công cụ không tồn tại: {', '.join(unknown)}")
    quoted = [name.replace("__", ".") for name in _QUOTED_TOOL_RE.findall(steps_md)]
    missing = sorted({name for name in quoted if name not in tools})
    if missing:
        problems.append(f"Các bước nhắc công cụ không có trong danh sách công cụ: {', '.join(missing)}")
    return problems
