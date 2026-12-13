"""The values of an ERP entry: checks and the exact form strings. Pure: no DB, no I/O.

Nothing is silently rewritten: a value the form would not receive exactly as given is refused, so what the
user approves is what the ERP gets.
"""

import re
from collections.abc import Mapping
from datetime import date
from typing import Any, Literal

from app.core.errors import InvalidInput
from app.core.security import args_sha256

Kind = Literal["timesheet", "requisition"]

FIELDS: dict[Kind, tuple[str, ...]] = {
    "timesheet": ("employee_code", "project_code", "work_date", "hours", "task", "note"),
    "requisition": ("employee_code", "project_code", "material_code", "quantity", "needed_by", "note"),
}
FIELD_LABELS = {
    "employee_code": "Mã nhân viên",
    "project_code": "Dự án",
    "work_date": "Ngày công",
    "hours": "Số giờ",
    "task": "Công việc",
    "material_code": "Mã vật tư",
    "quantity": "Số lượng",
    "needed_by": "Ngày cần hàng",
    "note": "Ghi chú",
}
MAX_TEXT = 200
MAX_HOURS = 12
MAX_QUANTITY = 100_000
CODE_RE = re.compile(r"[A-Z0-9-]{1,20}")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def entry_sha256(kind: Kind, fields: Mapping[str, str]) -> str:
    """Digest of the exact form values; the browser service computes the same (`browser/main.py`)."""
    return args_sha256({"kind": kind, "fields": dict(fields)})


def _text(name: str, value: str, *, required: bool) -> str:
    label = FIELD_LABELS[name]
    if required and not value:
        raise InvalidInput(f"Thiếu {label.lower()}.")
    if value != value.strip() or not value.isprintable() or len(value) > MAX_TEXT:
        raise InvalidInput(
            f"{label} phải là một dòng, tối đa {MAX_TEXT} ký tự, không thừa khoảng trắng ở hai đầu."
        )
    return value


def _code(name: str, value: str) -> str:
    if not CODE_RE.fullmatch(value):
        raise InvalidInput(f"{FIELD_LABELS[name]} không hợp lệ.")
    return value


def _date(name: str, value: str) -> str:
    try:
        if not _DATE_RE.fullmatch(value):
            raise ValueError
        date.fromisoformat(value)
    except ValueError as exc:
        raise InvalidInput(f"{FIELD_LABELS[name]} phải có dạng YYYY-MM-DD.") from exc
    return value


def _number(name: str, value: float, maximum: float, step: float) -> str:
    steps = value / step
    if not 0 < value <= maximum or abs(steps - round(steps)) > 1e-6:
        raise InvalidInput(
            f"{FIELD_LABELS[name]} phải lớn hơn 0, không quá {maximum:g} và là bội số của {step:g}."
        )
    return str(int(value)) if float(value).is_integer() else f"{value:.2f}".rstrip("0")


def form_fields(kind: Kind, values: Mapping[str, Any], today: date) -> dict[str, str]:
    """The form's fields, as the strings that will be typed, from validated tool arguments."""
    fields = {
        "employee_code": _code("employee_code", values["employee_code"]),
        "project_code": _code("project_code", values["project_code"]),
    }
    if kind == "timesheet":
        fields["work_date"] = _date("work_date", values["work_date"])
        if date.fromisoformat(fields["work_date"]) > today:
            raise InvalidInput("Ngày công không được ở tương lai.")
        fields["hours"] = _number("hours", values["hours"], MAX_HOURS, 0.5)
        fields["task"] = _text("task", values["task"], required=True)
    else:
        fields["material_code"] = _code("material_code", values["material_code"])
        fields["quantity"] = _number("quantity", values["quantity"], MAX_QUANTITY, 0.01)
        fields["needed_by"] = _date("needed_by", values["needed_by"])
    fields["note"] = _text("note", values.get("note") or "", required=False)
    return fields
