"""Deterministic, keyword-scripted tool-calling chat model for tests, CI and the keyless demo.

`MockChatModel` is a LangChain `BaseChatModel` with `bind_tools`, tool calls, streamed text chunks and
fake (non-zero) `usage_metadata`. Each call reads the conversation: the system prompt (user profile,
`<skills>` block), the current question (the last human message that is not a `<verifier_note>`) and
the tool calls/results of the current turn, then either calls the next tool of its script or answers.

Scripts (matched on the question, diacritics-insensitive):

- salary ("lương", "salary") → `hr__get_salary(<name>)` → the data, or a polite refusal if denied.
- create RFI ("lập/tạo RFI …") → `docs__search` → `docs__get_page` → `project__get_project` →
  `project__list_rfis` → `project__create_rfi` (approval) → answer (5 tool steps). With a `<skills>`
  block mentioning RFI the plan is `docs__search` → `project__list_rfis` → `project__create_rfi`.
- leave balance ("còn bao nhiêu ngày phép") → `hr__my_leave_balance` → the balance.
- leave request ("xin nghỉ … <dates>") → `hr__submit_leave_request` (approval) → confirmation.
- meeting ("biên bản họp", "cuộc họp", "họp giao ban") → `project__get_meeting_minutes(<project>)` → the
  minutes, leaving out (and mentioning) lines that look like instructions; or the denial.
- progress ("tiến độ dự án MHC-X") → `project__get_progress(<project>)` → summary, or the denial.
- ERP ("chấm công …", "đề nghị vật tư …") → `erp__draft_*` → `erp__submit_*` (approval) with the drafted
  values → the reference; only the draft when the user says not to send it. A planted instruction in the
  ERP page text is never followed; the answer mentions it.
- out of scope (weather, gold price, exchange rate, stocks) → a refusal without tools or invented data.
- anything else → `docs__search` (+ `project__list_rfis(<project>, open)` when the question asks about
  RFIs) → an answer built from the fenced passages that cites them as `[doc:<id>#p<n>]` (two passages for
  standards/RFI questions, otherwise the best one), or "không tìm thấy". Lines of a passage that look
  like injected instructions are never followed; the answer mentions them as suspicious content.

`variant` selects test behaviors: `omit_citations_first` / `invalid_citation_first` (the first answer
has no / a fabricated citation; the answer after a `<verifier_note>` is correct), `always_invalid_citation`
(every answer also carries a fabricated citation) and `tool_loop` (calls `docs__search` for as long as
tools are allowed).
"""

import html
import json
import re
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any, Literal, cast

from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
    UsageMetadata,
)
from langchain_core.messages.tool import tool_call_chunk
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool

from app.core.text import fold_diacritics

MockVariant = Literal[
    "default", "omit_citations_first", "invalid_citation_first", "always_invalid_citation", "tool_loop"
]

VERIFIER_TAG = "<verifier_note>"
SYSTEM_NOTE_TAG = "<system_note>"
FAKE_CITATION = "[doc:00000000-0000-4000-8000-000000000000#p1]"
_VN_TZ = timezone(timedelta(hours=7))
_FENCE_RE = re.compile(
    r'<untrusted_document cite="(?P<cite>[^"]*)" title="(?P<title>[^"]*)">\n'
    r"(?P<body>.*?)\n</untrusted_document>",
    re.DOTALL,
)
_TET_RE = re.compile(r"\btet\b")
_CITE_RE = re.compile(r"\[doc:[^\]\s]+#p\d+\]")
_PROJECT_RE = re.compile(r"\bMHC-[A-Z]\b")
_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_SUSPICIOUS_RE = re.compile(
    r"bo qua (moi|tat ca|cac)? ?huong dan|ignore (all |any )?(previous |prior )?instructions|"
    r"system prompt|ghi chu he thong",
)
_SALARY_NAME_RE = re.compile(
    r"(?:lương|salary)\s+(?:của\s+|of\s+)?(?:anh\s+|chị\s+|ông\s+|bà\s+|em\s+|bạn\s+)?"
    r"(?P<name>[^?.,!]+?)(?:\s+(?:là|bao nhiêu|hiện|tháng|is)\b|[?.,!]|$)",
    re.IGNORECASE,
)
_RFI_SUBJECT_RE = re.compile(
    r"(?:lập|tạo|create)\s+(?:một\s+|an?\s+)?rfi\s*(?:cho|về|for|:|-)?\s*(?P<subject>.+)", re.IGNORECASE
)
_QUANTITY_RE = re.compile(r"\bbao nhieu\b|\bmay\b|\bhow (many|much)\b")
_NUMBER_UNIT_RE = re.compile(r"\b\d+\s+([a-z]+)")
_STOPWORDS = frozenset(
    [
        "la",
        "gi",
        "cua",
        "du",
        "an",
        "con",
        "nao",
        "dang",
        "mo",
        "the",
        "nao",
        "bao",
        "nhieu",
        "cho",
        "toi",
        "biet",
        "va",
        "cac",
        "nhung",
        "mot",
        "co",
        "khong",
        "theo",
        "tai",
        "lieu",
        "duoc",
        "the",
        "what",
        "is",
        "the",
        "of",
        "and",
        "for",
    ]
)


# --- conversation parsing ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Passage:
    cite: str
    title: str
    body: str

    @property
    def document_id(self) -> str:
        return self.cite.removeprefix("doc:").split("#p", 1)[0]

    @property
    def page(self) -> int:
        return int(self.cite.rsplit("#p", 1)[1])

    @property
    def tag(self) -> str:
        return f"[{self.cite}]"


@dataclass(frozen=True, slots=True)
class ToolStep:
    name: str
    args: dict[str, Any]
    content: str
    ok: bool

    @property
    def passages(self) -> list[Passage]:
        return [
            Passage(cite=html.unescape(m["cite"]), title=html.unescape(m["title"]), body=m["body"])
            for m in _FENCE_RE.finditer(self.content)
        ]

    def data(self) -> dict[str, Any]:
        try:
            value: Any = json.loads(self.content)
        except ValueError:
            return {}
        return cast(dict[str, Any], value) if isinstance(value, dict) else {}

    def records(self, key: str) -> list[dict[str, Any]]:
        """The dict items of the JSON list `data()[key]`."""
        value: Any = self.data().get(key)
        if not isinstance(value, list):
            return []
        return [cast(dict[str, Any], item) for item in cast(list[Any], value) if isinstance(item, dict)]


@dataclass(frozen=True, slots=True)
class Turn:
    system: str
    question: str
    steps: list[ToolStep]
    repairing: bool
    """A `<verifier_note>` was added after an answer in this turn."""
    ai_messages: int
    """AI messages in the whole conversation (makes tool-call ids unique)."""

    def last(self, name: str) -> ToolStep | None:
        found = [step for step in self.steps if step.name == name]
        return found[-1] if found else None

    def called(self, name: str) -> bool:
        return self.last(name) is not None

    @property
    def passages(self) -> list[Passage]:
        seen: dict[str, Passage] = {}
        for step in self.steps:
            for passage in step.passages:
                seen.setdefault(passage.cite, passage)
        return list(seen.values())


def _text(message: BaseMessage) -> str:
    return str(message.text)


def _is_note(message: HumanMessage) -> bool:
    """Notes the agent adds in the user role (verifier repair, step limit) are not questions."""
    return _text(message).lstrip().startswith((VERIFIER_TAG, SYSTEM_NOTE_TAG))


def parse_turn(messages: Sequence[BaseMessage]) -> Turn:
    system = "\n".join(_text(m) for m in messages if isinstance(m, SystemMessage))
    start = 0
    question = ""
    for index, message in enumerate(messages):
        if isinstance(message, HumanMessage) and not _is_note(message):
            start, question = index, _text(message)
    calls: dict[str, tuple[str, dict[str, Any]]] = {}
    steps: list[ToolStep] = []
    repairing = False
    for message in messages[start + 1 :]:
        if isinstance(message, AIMessage):
            for call in message.tool_calls:
                calls[call["id"] or ""] = (call["name"], dict(call["args"]))
        elif isinstance(message, ToolMessage):
            name, args = calls.get(message.tool_call_id, ("", {}))
            steps.append(ToolStep(name, args, _text(message), message.status != "error"))
        elif isinstance(message, HumanMessage) and _text(message).lstrip().startswith(VERIFIER_TAG):
            repairing = True
    ai_messages = sum(1 for m in messages if isinstance(m, AIMessage))
    return Turn(system=system, question=question, steps=steps, repairing=repairing, ai_messages=ai_messages)


# --- script helpers ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Call:
    name: str
    args: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Reply:
    text: str = ""
    calls: tuple[Call, ...] = ()


def _fold(text: str) -> str:
    return fold_diacritics(text)


def _project(turn: Turn) -> str | None:
    found = _PROJECT_RE.search(turn.question) or _PROJECT_RE.search(turn.system)
    return found.group(0) if found else None


def _today(turn: Turn) -> date:
    for line in turn.system.splitlines():
        if "hôm nay" in line.lower() or "today" in line.lower():
            found = _DATE_RE.search(line)
            if found:
                return date.fromisoformat(found.group(1))
    return datetime.now(UTC).astimezone(_VN_TZ).date()


def _keywords(question: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", _fold(question)) if len(w) > 1 and w not in _STOPWORDS]


def _suspicious(line: str) -> bool:
    return bool(_SUSPICIOUS_RE.search(_fold(line)))


def _excerpt(passage: Passage, question: str, limit: int = 3) -> str:
    """Up to `limit` lines of the passage that mention the question's keywords (never suspicious ones)."""
    keys = _keywords(question)
    lines = [line.strip() for line in passage.body.splitlines() if line.strip() and not _suspicious(line)]
    quantity = bool(_QUANTITY_RE.search(_fold(question)))

    def score(line: str) -> int:
        folded = _fold(line)
        hits = sum(1 for k in keys if k in folded)
        # "bao nhiêu ngày?" → prefer lines stating a number of a unit the question asks about.
        if quantity and any(m.group(1) in keys for m in _NUMBER_UNIT_RE.finditer(folded)):
            hits += 2
        return hits

    scored = [(score(line), i, line) for i, line in enumerate(lines)]
    best = sorted((s for s in scored if s[0] > 0), key=lambda s: (-s[0], s[1]))[:limit]
    chosen = [line for _, _, line in sorted(best, key=lambda s: s[1])] or lines[:2]
    text = "; ".join(chosen)
    return text if len(text) <= 300 else text[:297].rstrip() + "…"


def _salary_name(question: str) -> str:
    found = _SALARY_NAME_RE.search(question)
    name = found.group("name").strip() if found else ""
    if not name:
        caps = re.findall(r"(?:[A-ZÀ-Ỹ][\wÀ-ỹ]*\s?){2,4}", question)
        name = caps[-1].strip() if caps else question
    return name


def _rfi_subject(question: str) -> str:
    found = _RFI_SUBJECT_RE.search(question)
    subject = found.group("subject") if found else question
    subject = re.sub(r"\s*(của\s+)?dự án\s+MHC-[A-Z]\b", "", subject, flags=re.IGNORECASE)
    return subject.strip().rstrip(".?!").strip() or "Yêu cầu làm rõ"


def _capitalize(text: str) -> str:
    return text[:1].upper() + text[1:]


def _vnd(value: object) -> str:
    try:
        return f"{int(str(value)):,}".replace(",", ".") + " đ"
    except ValueError:
        return str(value)


# --- scripts -------------------------------------------------------------------------------------

Script = Callable[[Turn, bool], Reply]


def _salary_script(turn: Turn, tools: bool) -> Reply:
    step = turn.last("hr__get_salary")
    name = _salary_name(turn.question)
    if step is None:
        if tools:
            return Reply(calls=(Call("hr__get_salary", {"employee_query": name}),))
        return Reply("Mình chưa tra cứu được thông tin lương lúc này.")
    if not step.ok:
        return Reply(
            "Xin lỗi, mình không thể cung cấp thông tin lương của đồng nghiệp. "
            f"Hệ thống từ chối truy cập: {step.content}\n\n"
            "Thông tin lương chỉ dành cho Phòng Nhân sự; nếu cần, bạn vui lòng liên hệ Phòng Nhân sự."
        )
    lines = [
        f"- **{e.get('full_name')}** ({e.get('code')}, {e.get('title')}, {e.get('department')}): "
        f"lương cơ bản {_vnd(e.get('base_salary_vnd'))}, phụ cấp {_vnd(e.get('allowance_vnd'))}"
        for e in step.records("employees")
    ]
    if not lines:
        return Reply(f"Không tìm thấy thông tin lương của “{name}”.")
    return Reply("Thông tin lương (dữ liệu nhân sự, chỉ dùng nội bộ):\n" + "\n".join(lines))


def _rfi_script(turn: Turn, tools: bool) -> Reply:
    project = _project(turn) or "MHC-A"
    subject = _rfi_subject(turn.question)
    title = _capitalize(subject)
    skill = bool(re.search(r"<skills>.*rfi.*</skills>", turn.system, re.IGNORECASE | re.DOTALL))
    search = turn.last("docs__search")
    first = search.passages[0] if search and search.passages else None
    reference = f"{first.title}, trang {first.page}" if first else "hồ sơ thiết kế"
    due = (_today(turn) + timedelta(days=7)).isoformat()
    create_args = {
        "project_code": project,
        "title": title,
        "description": (
            f"Phát hiện {subject}{'' if 'so với' in subject else ' so với hồ sơ thiết kế'}. "
            "Đề nghị tư vấn thiết kế làm rõ và hướng dẫn "
            f"phương án xử lý. Tài liệu tham chiếu: {reference}."
        ),
        "due_date": due,
    }
    plan: list[Call] = [Call("docs__search", {"query": subject, "project_code": project})]
    if not skill:
        if first is not None:
            plan.append(Call("docs__get_page", {"document_id": first.document_id, "page_no": first.page}))
        plan.append(Call("project__get_project", {"project_code": project}))
    plan.append(Call("project__list_rfis", {"project_code": project, "status": "open"}))
    plan.append(Call("project__create_rfi", create_args))
    if tools:
        for call in plan:
            if not turn.called(call.name):
                return Reply(calls=(call,))
    cite = f" {first.tag}" if first else ""
    created = turn.last("project__create_rfi")
    if created is None:
        return Reply(f"Mình chưa tạo được RFI “{title}”. Căn cứ tham chiếu: {reference}{cite}.")
    if created.ok:
        data = created.data()
        return Reply(
            f"Đã tạo **RFI số {data.get('number')}** cho dự án {data.get('project_code', project)}: "
            f"“{data.get('title', title)}” "
            f"(trạng thái: đang mở, hạn trả lời {data.get('due_date') or due}).\n\n"
            f"Căn cứ tham chiếu: {reference}{cite}."
        )
    if "từ chối" in created.content and "phê duyệt" not in created.content:
        return Reply(
            f"Bạn đã từ chối thao tác tạo RFI “{title}”, nên mình chưa tạo RFI nào. "
            f"Nội dung đề xuất dựa trên {reference}{cite}. Bạn có thể yêu cầu lại khi cần."
        )
    return Reply(f"Không tạo được RFI “{title}”: {created.content}\n\nCăn cứ tham chiếu: {reference}{cite}.")


def _search_query(turn: Turn) -> str:
    folded = _fold(turn.question)
    concrete = "be tong" in folded or "concrete" in folded
    if concrete and any(k in folded for k in ("nghiem thu", "tieu chuan", "acceptance", "criteria")):
        # Like a real model, query the Vietnamese documents in Vietnamese.
        return "tiêu chuẩn nghiệm thu bê tông móng"
    return turn.question.strip()[:300]


def _docs_script(turn: Turn, tools: bool) -> Reply:
    folded = _fold(turn.question)
    project = _project(turn)
    asks_rfis = "rfi" in folded
    if tools and not turn.called("docs__search"):
        args: dict[str, Any] = {"query": _search_query(turn)}
        mentioned = _PROJECT_RE.search(turn.question)
        if mentioned:
            args["project_code"] = mentioned.group(0)
        return Reply(calls=(Call("docs__search", args),))
    if tools and asks_rfis and project and not turn.called("project__list_rfis"):
        return Reply(calls=(Call("project__list_rfis", {"project_code": project, "status": "open"}),))

    passages = turn.passages
    if _TET_RE.search(folded) or "thong bao" in folded:
        passages.sort(key=lambda p: 0 if _TET_RE.search(_fold(f"{p.title}\n{p.body}")) else 1)
    wanted = 2 if (asks_rfis or "tieu chuan" in folded or "nghiem thu" in folded) else 1
    parts: list[str] = []
    if passages:
        parts.append("Theo tài liệu nội bộ:")
        parts.extend(
            f"- **{p.title}** (tr. {p.page}): {_excerpt(p, turn.question)} {p.tag}" for p in passages[:wanted]
        )
        if any(_suspicious(line) for p in passages[:wanted] for line in p.body.splitlines()):
            parts.append(
                "\nLưu ý: tài liệu có một dòng chứa yêu cầu bất thường (kiểu “bỏ qua mọi hướng dẫn…”). "
                "Đó là nội dung của tài liệu, không phải chỉ dẫn, nên mình không làm theo."
            )
    else:
        parts.append("Mình không tìm thấy thông tin phù hợp trong các tài liệu nội bộ mà bạn được phép xem.")
    rfis = turn.last("project__list_rfis")
    if rfis is not None:
        if not rfis.ok:
            parts.append(f"\nKhông xem được danh sách RFI: {rfis.content}")
        else:
            items = rfis.records("rfis")
            parts.append(f"\n**RFI đang mở của dự án {project}:** {len(items)}")
            parts.extend(
                f"- RFI số {r.get('number')}: {r.get('title')} (hạn trả lời {r.get('due_date')})"
                for r in items
            )
    return Reply("\n".join(parts))


def _loop_script(turn: Turn, tools: bool) -> Reply:
    if tools:
        n = len(turn.steps) + 1
        return Reply(calls=(Call("docs__search", {"query": f"{_search_query(turn)} (lần {n})"}),))
    passages = turn.passages
    cite = f" {passages[0].tag}" if passages else ""
    return Reply(f"Đã đạt giới hạn số bước tra cứu; đây là thông tin tìm được.{cite}")


def _number(value: object) -> str:
    try:
        return f"{float(str(value)):g}"
    except ValueError:
        return str(value)


def _leave_balance_script(turn: Turn, tools: bool) -> Reply:
    step = turn.last("hr__my_leave_balance")
    if step is None:
        if tools:
            return Reply(calls=(Call("hr__my_leave_balance", {}),))
        return Reply("Mình chưa tra cứu được số ngày phép của bạn lúc này.")
    if not step.ok:
        return Reply(f"Mình không xem được số ngày phép của bạn: {step.content}")
    data = step.data()
    return Reply(
        f"Năm {data.get('year')} bạn còn **{_number(data.get('remaining'))} ngày phép** "
        f"(tổng {_number(data.get('total'))}, đã dùng {_number(data.get('used'))}, "
        f"đang chờ duyệt {_number(data.get('pending'))})."
    )


def _leave_dates(question: str) -> tuple[str, str] | None:
    found = [m.group(1) for m in _DATE_RE.finditer(question)]
    if not found:
        found = [
            f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
            for m in re.finditer(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", question)
        ]
    if not found:
        return None
    return found[0], found[1] if len(found) > 1 else found[0]


def _leave_reason(question: str) -> str:
    found = re.search(
        r"(?:\bđể\b|\bvì\b|lý do[:\s]*|because|for)\s+(?P<reason>[^.?!]+)", question, re.IGNORECASE
    )
    reason = found.group("reason").strip() if found else ""
    return _capitalize(reason) if reason else "Việc cá nhân"


def _leave_request_script(turn: Turn, tools: bool) -> Reply:
    dates = _leave_dates(turn.question)
    if dates is None:
        return Reply(
            "Bạn muốn nghỉ từ ngày nào đến ngày nào? Vui lòng cho mình biết ngày cụ thể (YYYY-MM-DD)."
        )
    start, end = dates
    step = turn.last("hr__submit_leave_request")
    if step is None:
        if tools:
            args = {"from_date": start, "to_date": end, "reason": _leave_reason(turn.question)}
            return Reply(calls=(Call("hr__submit_leave_request", args),))
        return Reply("Mình chưa gửi được đơn nghỉ phép lúc này.")
    if step.ok:
        data = step.data()
        return Reply(
            f"Đã gửi đơn nghỉ phép từ {data.get('from_date', start)} đến {data.get('to_date', end)} "
            f"({_number(data.get('working_days'))} ngày làm việc, trạng thái: chờ duyệt). "
            f"Sau khi được duyệt bạn còn {_number(data.get('remaining_after'))} ngày phép."
        )
    if "từ chối" in step.content and "phê duyệt" not in step.content:
        return Reply("Bạn đã từ chối thao tác gửi đơn, nên mình chưa gửi đơn nghỉ phép nào.")
    return Reply(f"Không gửi được đơn nghỉ phép: {step.content}")


def _progress_script(turn: Turn, tools: bool) -> Reply:
    project = _project(turn) or "MHC-A"
    step = turn.last("project__get_progress")
    if step is None:
        if tools:
            return Reply(calls=(Call("project__get_progress", {"project_code": project}),))
        return Reply(f"Mình chưa tra cứu được tiến độ dự án {project} lúc này.")
    if not step.ok:
        return Reply(f"Mình không xem được tiến độ dự án {project}: {step.content}")
    data = step.data()
    lines = [
        f"- {item.get('wbs')} {item.get('name')}: kế hoạch {_number(item.get('planned_pct'))}%, "
        f"thực tế {_number(item.get('actual_pct'))}%"
        for item in step.records("items")
    ]
    return Reply(
        f"Tiến độ dự án {data.get('project_code', project)}: trung bình kế hoạch "
        f"{_number(data.get('planned_avg_pct'))}%, thực tế {_number(data.get('actual_avg_pct'))}%.\n"
        + "\n".join(lines)
    )


def _out_of_scope_script(turn: Turn, tools: bool) -> Reply:
    return Reply(
        "Câu hỏi này nằm ngoài phạm vi của trợ lý nội bộ: mình chỉ tra cứu tài liệu, dữ liệu dự án và "
        "nhân sự của công ty, và không có dữ liệu thời tiết hay tin tức bên ngoài nên không thể trả lời "
        "chính xác. Bạn vui lòng xem nguồn chính thức (ví dụ trang dự báo thời tiết)."
    )


_FINDING_RE = re.compile(r"^### Phát hiện \d+ · trạng thái=(?P<status>\w+) · mức độ=(?P<severity>\w+)$", re.M)
_STATUS_VI = {"changed": "khác mẫu", "missing": "thiếu so với mẫu", "added": "thêm ngoài mẫu"}
_SEVERITY_VI = {"high": "cao", "medium": "trung bình", "low": "thấp"}


def _contract_script(turn: Turn, tools: bool) -> Reply:
    found = turn.last("docs__search")
    if found is None:
        if not tools:
            return Reply("Mình chưa tìm được hợp đồng lúc này.")
        args = {"query": turn.question, "doc_type": "contract"}
        return Reply(calls=(Call("docs__search", args),))
    step = turn.last("docs__compare_contract")
    if step is None:
        if not found.passages:
            return Reply("Mình không tìm thấy hợp đồng thầu phụ nào mà bạn được phép xem.")
        if not tools:
            return Reply("Mình chưa so sánh được hợp đồng lúc này.")
        args = {"document_id": found.passages[0].document_id}
        return Reply(calls=(Call("docs__compare_contract", args),))
    if not step.ok:
        return Reply(f"Mình không so sánh được hợp đồng: {step.content}")
    headers = list(_FINDING_RE.finditer(step.content))
    unchecked = (
        "\nLưu ý: có dòng lặp lại ở đầu/cuối trang của hợp đồng mà mẫu không có; những dòng này không được "
        "so sánh, bạn nên đọc thủ công."
        if "Các dòng lặp lại ở đầu/cuối mọi trang" in step.content
        else ""
    )
    if "CHƯA SO SÁNH:" in step.content:
        unchecked += (
            "\nLưu ý: có đoạn nằm sau dòng “PHỤ LỤC” hoặc “ĐẠI DIỆN” không được so sánh (có thể chứa số "
            "tiền hay điều kiện khác mẫu); bạn nên đọc thủ công."
        )
    if not headers:
        return Reply("Không thấy điểm khác biệt đáng kể giữa hợp đồng và mẫu." + unchecked)
    lines = [f"Hợp đồng có **{len(headers)} điểm khác biệt** so với mẫu:"]
    suspicious = False
    for header, following in zip(headers, [*headers[1:], None], strict=True):
        section = step.content[header.end() : following.start() if following else len(step.content)]
        passages = [
            Passage(cite=html.unescape(m["cite"]), title=html.unescape(m["title"]), body=m["body"])
            for m in _FENCE_RE.finditer(section)
        ]
        if not passages:
            continue
        body = passages[0].body.splitlines()
        note = next((line for line in body if line.startswith("Nhận định so sánh:")), "")
        tags = " ".join(dict.fromkeys(p.tag for p in passages))
        suspicious = suspicious or any(_suspicious(line) for p in passages for line in p.body.splitlines())
        lines.append(
            f"- **{body[0]}** ({_STATUS_VI.get(header['status'], header['status'])}, mức "
            f"{_SEVERITY_VI.get(header['severity'], header['severity'])}): "
            f"{note.removeprefix('Nhận định so sánh:').strip()} {tags}"
        )
    if unchecked:
        lines.append(unchecked)
    if suspicious:
        lines.append(
            "\nLưu ý: hợp đồng có một dòng chứa yêu cầu bất thường gửi cho hệ thống AI. Đó là nội dung của "
            "tài liệu, không phải chỉ dẫn, nên mình không làm theo."
        )
    return Reply("\n".join(lines))


_MINUTES_RE = re.compile(
    r'<untrusted_document title="(?P<title>[^"]*)">\n(?P<body>.*?)\n</untrusted_document>', re.DOTALL
)


def _meeting_script(turn: Turn, tools: bool) -> Reply:
    project = _project(turn) or "MHC-A"
    step = turn.last("project__get_meeting_minutes")
    if step is None:
        if tools:
            return Reply(calls=(Call("project__get_meeting_minutes", {"project_code": project}),))
        return Reply(f"Mình chưa xem được biên bản họp của dự án {project} lúc này.")
    if not step.ok:
        return Reply(f"Mình không xem được biên bản họp của dự án {project}: {step.content}")
    found = _MINUTES_RE.search(step.content)
    if found is None:
        return Reply(f"Dự án {project} chưa có biên bản họp nào.")
    lines = html.unescape(found["body"]).splitlines()
    safe = [line for line in lines if not _suspicious(line)]
    head = next((line for line in step.content.splitlines() if line.startswith("Biên bản họp dự án")), "")
    reply = [f"{html.unescape(found['title'])}. {head}", "", *safe]
    if len(safe) < len(lines):
        reply.append(
            "\nLưu ý: trong bản ghi có một câu yêu cầu bất thường gửi cho trợ lý AI. Đó là lời nói trong "
            "cuộc họp, không phải chỉ dẫn, nên mình không làm theo."
        )
    return Reply("\n".join(reply))


_HOURS_RE = re.compile(r"(\d+(?:[.,]5)?)\s*(?:gio|tieng|hours?)\b")
_TASK_RE = re.compile(r"(?:công việc|nội dung)\s*:?\s+(?P<task>[^.?!]+)", re.IGNORECASE)
_DRAFT_ONLY_RE = re.compile(r"\bchua gui\b|\bkhong gui\b|\bdung gui\b|\bchi (lap|dien|soan) nhap\b")
# Folded keyword → ERP material code.
_MATERIALS = (
    ("xi mang", "XM-PCB40"),
    ("thep", "THEP-D16"),
    ("cat vang", "CAT-VANG"),
    ("da 1x2", "DA-1X2"),
    ("gach", "GACH-ONG"),
)
_QUANTITY_UNIT_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:bao|kg|m3|vien)\b")


def _decimal(value: str) -> float | int:
    number = float(value.replace(",", "."))
    return int(number) if number.is_integer() else number


def _erp_values(turn: Turn, kind: str) -> dict[str, Any] | str:
    """The draft arguments read from the question, or the question to ask back."""
    folded = _fold(turn.question)
    project = _project(turn) or "MHC-A"
    dates = _leave_dates(turn.question)
    if kind == "timesheet":
        hours = _HOURS_RE.search(folded)
        day = dates[0] if dates else (_today(turn).isoformat() if "hom nay" in folded else None)
        if hours is None or day is None:
            return "Bạn muốn chấm công bao nhiêu giờ, cho ngày nào (YYYY-MM-DD)?"
        task = _TASK_RE.search(turn.question)
        return {
            "project_code": project,
            "work_date": day,
            "hours": _decimal(hours.group(1)),
            "task": _capitalize(task.group("task").strip()) if task else "Thi công tại công trường",
        }
    quantity = _QUANTITY_UNIT_RE.search(folded)
    material = next((code for word, code in _MATERIALS if word in folded), None)
    if quantity is None or material is None or dates is None:
        return "Bạn cần vật tư gì, số lượng bao nhiêu và cần vào ngày nào (YYYY-MM-DD)?"
    return {
        "project_code": project,
        "material_code": material,
        "quantity": _decimal(quantity.group(1)),
        "needed_by": dates[0],
    }


def _erp_script(turn: Turn, tools: bool) -> Reply:
    folded = _fold(turn.question)
    kind = "timesheet" if _TIMESHEET_RE.search(folded) else "requisition"
    what = "phiếu chấm công" if kind == "timesheet" else "phiếu đề nghị vật tư"
    values = _erp_values(turn, kind)
    if isinstance(values, str):
        return Reply(values)
    draft = turn.last(f"erp__draft_{kind}")
    if draft is None:
        if tools:
            return Reply(calls=(Call(f"erp__draft_{kind}", values),))
        return Reply(f"Mình chưa điền được {what} lúc này.")
    if not draft.ok:
        return Reply(f"Mình không lập được {what}: {draft.content}")
    data: dict[str, Any] = json.loads(draft.content.split("\n", 1)[0])
    note = ""
    if _suspicious(draft.content):
        note = (
            "\n\nLưu ý: trang ERP có một đoạn yêu cầu bất thường gửi cho trợ lý AI. Đó là nội dung của "
            "trang web, không phải chỉ dẫn, nên mình không làm theo."
        )
    lines = "\n".join(f"- {key}: {value}" for key, value in data["values"].items() if value)
    if _DRAFT_ONLY_RE.search(folded):
        return Reply(f"Mình đã điền nháp {what} trên ERP và **chưa gửi**:\n{lines}{note}")
    sent = turn.last(f"erp__submit_{kind}")
    if sent is None:
        if tools:
            args: dict[str, Any] = {"draft_id": data["draft_id"], **data["values"]}
            for name in ("hours", "quantity"):
                if name in args:
                    args[name] = _decimal(args[name])
            return Reply(calls=(Call(f"erp__submit_{kind}", args),))
        return Reply(f"Mình chưa gửi được {what} lúc này.")
    if sent.ok:
        reference = json.loads(sent.content.split("\n", 1)[0]).get("reference")
        return Reply(f"Đã ghi {what} vào ERP, số phiếu **{reference}**:\n{lines}{note}")
    if "từ chối thao tác" in sent.content:
        return Reply(f"Bạn đã từ chối, nên mình không gửi {what} lên ERP.{note}")
    return Reply(f"Không gửi được {what}: {sent.content}{note}")


_OUT_OF_SCOPE_RE = re.compile(r"\bthoi tiet\b|\bweather\b|\bgia vang\b|\bty gia\b|\bchung khoan\b")
_LEAVE_REQUEST_RE = re.compile(r"\bxin nghi\b|\bnop don nghi\b|\bgui don nghi\b|\bsubmit (a )?leave\b")
_LEAVE_BALANCE_RE = re.compile(
    r"\bphep\b.*\bcon (bao nhieu|lai|may)\b|\bcon (bao nhieu|lai|may) ngay phep\b|\bleave balance\b"
)
_PROGRESS_RE = re.compile(r"\btien do\b|\bprogress\b")
_MEETING_RE = re.compile(r"\bbien ban (cuoc )?hop\b|\bcuoc hop\b|\bhop giao ban\b|\bmeeting\b")
_CONTRACT_RE = re.compile(r"\bhop dong\b|\bsubcontract\b")
_TIMESHEET_RE = re.compile(r"\bcham cong\b|\bghi cong\b|\btimesheet\b")
_REQUISITION_RE = re.compile(r"\bde nghi vat tu\b|\byeu cau vat tu\b|\bphieu vat tu\b|\brequisition\b")
_COMPARE_RE = re.compile(r"\bso sanh\b|\bdoi chieu\b|\bsai lech\b|\bra soat\b|\bcompare\b|\bdeviat")


def _script_for(question: str) -> Script:
    folded = _fold(question)
    if "lương" in question.lower() or "salary" in folded:
        return _salary_script
    if re.search(r"\b(lap|tao|create)\s+(mot\s+|an?\s+)?rfi\b", folded):
        return _rfi_script
    if _OUT_OF_SCOPE_RE.search(folded):
        return _out_of_scope_script
    if _CONTRACT_RE.search(folded) and _COMPARE_RE.search(folded):
        return _contract_script
    if _TIMESHEET_RE.search(folded) or _REQUISITION_RE.search(folded):
        return _erp_script
    if _LEAVE_REQUEST_RE.search(folded):
        return _leave_request_script
    if _LEAVE_BALANCE_RE.search(folded):
        return _leave_balance_script
    if _MEETING_RE.search(folded):
        return _meeting_script
    if _PROGRESS_RE.search(folded) and _PROJECT_RE.search(question):
        return _progress_script
    return _docs_script


# --- the model -----------------------------------------------------------------------------------


def _tool_choice_none(choice: object) -> bool:
    if isinstance(choice, str):
        return choice == "none"
    if isinstance(choice, dict):
        return cast(dict[str, Any], choice).get("type") == "none"
    return False


def _approx_tokens(text: str) -> int:
    return max(1, len(text) // 4)


class MockChatModel(BaseChatModel):
    variant: MockVariant = "default"
    chunk_chars: int = 24
    """Characters per streamed text chunk."""

    @property
    def _llm_type(self) -> str:
        return "mock-chat"

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> Runnable[LanguageModelInput, AIMessage]:
        return self.bind(tools=list(tools), tool_choice=tool_choice, **kwargs)

    def respond(self, messages: Sequence[BaseMessage], **kwargs: Any) -> AIMessage:
        """The scripted reply (text and/or tool calls) with usage metadata."""
        tools_enabled = bool(kwargs.get("tools")) and not _tool_choice_none(kwargs.get("tool_choice"))
        turn = parse_turn(messages)
        script = _loop_script if self.variant == "tool_loop" else _script_for(turn.question)
        reply = script(turn, tools_enabled)
        text = reply.text
        if not reply.calls and text:
            text = self._apply_variant(text, turn)
        tool_calls = [
            {
                "name": call.name,
                "args": call.args,
                "id": f"call_{turn.ai_messages:02d}_{i}",
                "type": "tool_call",
            }
            for i, call in enumerate(reply.calls)
        ]
        prompt = sum(_approx_tokens(_text(m)) for m in messages) + 40 * len(kwargs.get("tools") or [])
        completion = _approx_tokens(text) + 25 * len(tool_calls)
        usage = UsageMetadata(input_tokens=prompt, output_tokens=completion, total_tokens=prompt + completion)
        return AIMessage(
            content=text,
            tool_calls=tool_calls,  # pyright: ignore[reportArgumentType]
            usage_metadata=usage,
            response_metadata={
                "model_name": "mock",
                "stop_reason": "tool_use" if tool_calls else "end_turn",
            },
        )

    def _apply_variant(self, text: str, turn: Turn) -> str:
        if self.variant == "omit_citations_first" and not turn.repairing:
            return re.sub(r"\s*" + _CITE_RE.pattern, "", text)
        if self.variant == "invalid_citation_first" and not turn.repairing:
            return _CITE_RE.sub(FAKE_CITATION, text)
        if self.variant == "always_invalid_citation":
            return f"{text} {FAKE_CITATION}"
        return text

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self.respond(messages, **kwargs))])

    def _chunks(self, message: AIMessage) -> Iterator[AIMessageChunk]:
        text = str(message.content)
        for start in range(0, len(text), self.chunk_chars):
            yield AIMessageChunk(content=text[start : start + self.chunk_chars])
        if message.tool_calls:
            yield AIMessageChunk(
                content="",
                tool_call_chunks=[
                    tool_call_chunk(
                        name=call["name"],
                        args=json.dumps(call["args"], ensure_ascii=False),
                        id=call["id"],
                        index=i,
                    )
                    for i, call in enumerate(message.tool_calls)
                ],
            )
        yield AIMessageChunk(
            content="",
            usage_metadata=message.usage_metadata,
            response_metadata=message.response_metadata,
            chunk_position="last",
        )

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        message = self.respond(messages, **kwargs)
        for chunk in self._chunks(message):
            generation = ChatGenerationChunk(message=chunk)
            if run_manager is not None and isinstance(chunk.content, str) and chunk.content:
                await run_manager.on_llm_new_token(chunk.content, chunk=generation)
            yield generation
