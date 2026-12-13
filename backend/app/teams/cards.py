"""Adaptive Cards of the Teams adapter, validated with the Teams SDK's card models.

Every value that comes from the model, a user or a document is a `TextRun` in a `RichTextBlock`, which
Teams shows literally: no Markdown, so no disguised links or auto-loaded images.
"""

import json
from collections.abc import Mapping
from typing import Any

from microsoft_teams.cards.core import AdaptiveCard

APPROVE_VERB = "approval.approve"
REJECT_VERB = "approval.reject"
CARD_CONTENT_TYPE = "application/vnd.microsoft.card.adaptive"
THUMBNAIL_CONTENT_TYPE = "application/vnd.microsoft.card.thumbnail"
MAX_CARD_BYTES = 24_000
"""Teams rejects bot messages of about 28 KB: a longer approval is decided on the web instead."""
MAX_COMMENT_CHARS = 1000

ARG_LABELS = {
    "project_code": "Dự án",
    "title": "Tiêu đề",
    "description": "Mô tả",
    "due_date": "Hạn",
    "from_date": "Từ ngày",
    "to_date": "Đến ngày",
    "reason": "Lý do",
    "document_id": "Mã tài liệu",
    "record": "Biên bản",
    "draft_id": "Mã bản nháp",
    "employee_code": "Mã nhân viên",
    "work_date": "Ngày làm việc",
    "hours": "Số giờ",
    "task": "Công việc",
    "note": "Ghi chú",
    "material_code": "Mã vật tư",
    "quantity": "Số lượng",
    "needed_by": "Cần trước ngày",
}
TOO_LONG_TO_SHOW = (
    "Nội dung quá dài để hiển thị đầy đủ trên Teams. Vui lòng mở cổng web để xem và duyệt yêu cầu này."
)


def _line(text: str, **style: Any) -> dict[str, Any]:
    return {"type": "RichTextBlock", "inlines": [{"type": "TextRun", "text": text, **style}]}


def _lines(text: str) -> list[dict[str, Any]]:
    """One block per line, so line breaks survive."""
    return [_line(part) for part in text.splitlines() if part.strip()] or [_line("—")]


def _card(body: list[dict[str, Any]], actions: list[dict[str, Any]] | None = None) -> AdaptiveCard:
    card: dict[str, Any] = {
        "type": "AdaptiveCard",
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "version": "1.4",
        "msteams": {"width": "full"},
        "body": body,
    }
    if actions:
        card["actions"] = actions
    return AdaptiveCard.model_validate(card)


def card_json(card: AdaptiveCard) -> dict[str, Any]:
    return card.model_dump(mode="json", by_alias=True, exclude_none=True)


def notice_card(heading: str, *texts: str) -> AdaptiveCard:
    """A card without buttons."""
    body = [_line(heading, weight="Bolder", size="Medium")]
    for text in texts:
        body.extend(_lines(text))
    return _card(body)


def approval_card(run_id: str, approval_id: str, summary: str, args: Mapping[str, Any]) -> AdaptiveCard:
    """The summary and every argument in full, with approve / reject buttons; without buttons when the
    values do not fit in one Teams message (nobody approves what they cannot see)."""
    body = [_line("Cần bạn phê duyệt", weight="Bolder", size="Medium"), *_lines(summary)]
    for name, value in args.items():
        shown = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=1)
        body.append(_line(ARG_LABELS.get(name, name), isSubtle=True, weight="Bolder"))
        body.extend(_lines(shown))
    body.append(
        {
            "type": "Input.Text",
            "id": "comment",
            "label": "Ghi chú (không bắt buộc)",
            "isMultiline": True,
            "maxLength": MAX_COMMENT_CHARS,
        }
    )
    data = {"run_id": run_id, "approval_id": approval_id}
    card = _card(
        body,
        [
            {
                "type": "Action.Execute",
                "title": "Duyệt",
                "verb": APPROVE_VERB,
                "style": "positive",
                "data": data,
            },
            {"type": "Action.Execute", "title": "Từ chối", "verb": REJECT_VERB, "data": data},
        ],
    )
    if len(json.dumps(card_json(card), ensure_ascii=False).encode("utf-8")) > MAX_CARD_BYTES:
        return notice_card("Cần bạn phê duyệt", TOO_LONG_TO_SHOW)
    return card


def document_card(title: str, page: int, quote: str | None) -> AdaptiveCard:
    """What the message extension inserts into a chat. `quote` is None when others must not see the text."""
    body = [_line(title, weight="Bolder"), _line(f"Trang {page}", isSubtle=True)]
    body.extend(
        _lines(quote)
        if quote is not None
        else [_line("Tài liệu có giới hạn quyền xem: mở trên cổng nội bộ để đọc nội dung.", italic=True)]
    )
    return _card(body)
