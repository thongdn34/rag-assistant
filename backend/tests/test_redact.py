import json
import uuid
from datetime import date, datetime
from decimal import Decimal

import pytest
from pydantic import BaseModel

from app.policy import REDACTED, is_sensitive_key, redact, redact_text


@pytest.mark.parametrize(
    "key",
    ["base_salary_vnd", "allowance_vnd", "salary", "Salary_History", "net_salary", "phone", "mobile_phone",
     "PhoneNumber"],
)  # fmt: skip
def test_sensitive_keys(key: str) -> None:
    assert is_sensitive_key(key)


@pytest.mark.parametrize("key", ["full_name", "email", "title", "employee_code", "allowance", "year"])
def test_non_sensitive_keys(key: str) -> None:
    assert not is_sensitive_key(key)


def test_recursive_redaction() -> None:
    value = {
        "employee": {"full_name": "Nguyễn Văn An", "phone": "0901 234 501", "email": "an.nguyen@mhc.example"},
        "salary": {"base_salary_vnd": 22_000_000},
        "items": [{"base_salary_vnd": 1, "allowance_vnd": 2, "title": "Kỹ sư"}, ("x", {"phone": None})],
        "count": 3,
        "ok": True,
        "none": None,
    }
    assert redact("hr.get_salary", value) == {
        "employee": {"full_name": "Nguyễn Văn An", "phone": REDACTED, "email": "an.nguyen@mhc.example"},
        "salary": REDACTED,
        "items": [
            {"base_salary_vnd": REDACTED, "allowance_vnd": REDACTED, "title": "Kỹ sư"},
            ["x", {"phone": REDACTED}],
        ],
        "count": 3,
        "ok": True,
        "none": None,
    }


def test_input_is_not_mutated() -> None:
    value = {"phone": "0901234501", "nested": {"salary": 1}}
    redact(None, value)
    assert value == {"phone": "0901234501", "nested": {"salary": 1}}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Gọi 0901 234 501 nhé", f"Gọi {REDACTED} nhé"),
        ("sdt: 0901234501.", f"sdt: {REDACTED}."),
        ("+84 901 234 501", REDACTED),
        ("0901.234.501", REDACTED),
        ("Ngày 2026-12-11, RFI số 12", "Ngày 2026-12-11, RFI số 12"),
        ("Mã NV0012345678 giữ nguyên", "Mã NV0012345678 giữ nguyên"),
        ("Lương 22.000.000 đồng", "Lương 22.000.000 đồng"),
    ],
)
def test_phone_numbers_in_text(text: str, expected: str) -> None:
    assert redact_text(text) == expected
    assert redact(None, {"reason": text}) == {"reason": expected}


def test_output_is_json_serializable() -> None:
    class Model(BaseModel):
        phone: str
        day: date

    value = {
        "id": uuid.UUID(int=1),
        "when": datetime(2026, 12, 11, 8, 30),
        "day": date(2026, 12, 11),
        "amount": Decimal("1.50"),
        "model": Model(phone="0901234501", day=date(2026, 1, 2)),
        "tags": {"a"},
    }
    result = redact("docs.search", value)
    json.dumps(result)
    assert isinstance(result, dict)
    assert result["id"] == "00000000-0000-0000-0000-000000000001"
    assert result["when"] == "2026-12-11T08:30:00"
    assert result["amount"] == "1.50"
    assert result["model"] == {"phone": REDACTED, "day": "2026-01-02"}
    assert result["tags"] == ["a"]


def test_redact_text_keeps_uuids_with_phone_like_groups() -> None:
    from app.policy.redact import redact_text

    approval = "approval_id=3f2b9c1e-7a4d-4e1b-9c2a-0412345678ab"
    assert redact_text(approval) == approval
    assert (
        redact_text("uuid 1b2c3d4e-0912-4345-8678-091234567890")
        == "uuid 1b2c3d4e-0912-4345-8678-091234567890"
    )
    assert "0912 345 678" not in redact_text("Gọi 0912 345 678 nhé")
