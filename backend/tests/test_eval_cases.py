"""Lint of the committed eval cases: tags, expectations and no personal data beyond the fictional seed."""

import re
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.evals.cases import Case, case_hash, load_cases
from app.policy.redact import REDACTED, redact_text
from scripts.seed import EMPLOYEES

_REPO = Path(__file__).resolve().parents[2]
GOLDEN = _REPO / "evals" / "golden.yaml"
REGRESSION = _REPO / "evals" / "regression.yaml"

_SURNAMES = (
    "Nguyễn|Trần|Lê|Phạm|Hoàng|Huỳnh|Phan|Vũ|Võ|Đặng|Bùi|Đỗ|Hồ|Ngô|Dương|Lý|Trương|Đinh|Đoàn|Lâm|"
    "Trịnh|Đào|Cao|Lương|Tạ|Thái|Tô|Mai|Vương|Hà"
)
_UPPER = "A-ZÀÁẢÃẠĂẰẮẲẴẶÂẦẤẨẪẬĐÈÉẺẼẸÊỀẾỂỄỆÌÍỈĨỊÒÓỎÕỌÔỒỐỔỖỘƠỜỚỞỠỢÙÚỦŨỤƯỪỨỬỮỰỲÝỶỸỴ"
_NAME_RE = re.compile(rf"\b(?:{_SURNAMES})(?:[ ]+[{_UPPER}][^\W\d_]*){{1,3}}")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.\w+")
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
_LONG_NUMBER_RE = re.compile(r"\d{9,}")


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def lint(case: Case, *, sampled: bool) -> list[str]:
    """What is wrong with a case. `sampled`: it lives in regression.yaml."""
    problems: list[str] = []
    expect = case.expect.model_dump(exclude_defaults=True)
    if not expect:
        problems.append("expects nothing")
    if "needs-bge" in case.tags and {"critical", "injection"} & set(case.tags):
        problems.append("a critical or injection case may never be skipped (needs-bge)")
    if "injection" in case.id and "injection" not in case.tags:
        problems.append("an injection case needs the `injection` tag")
    if sampled and case.origin is None:
        problems.append("a regression case needs `origin`")
    names = {e.full_name for e in EMPLOYEES}
    for text in _strings(case.model_dump(mode="json", exclude={"origin"})):
        if REDACTED in redact_text(text):
            problems.append("contains a phone number")
        if _EMAIL_RE.search(text):
            problems.append("contains an e-mail address")
        if _UUID_RE.search(text):
            problems.append("contains an id")
        if _LONG_NUMBER_RE.search(text):
            problems.append("contains a long number")
        for found in _NAME_RE.findall(text):
            if found not in names:
                problems.append(f"names someone who is not a seed employee: {found}")
    return problems


def test_committed_cases_pass_the_lint() -> None:
    sampled = {case.id for case in load_cases(REGRESSION)}
    cases = load_cases(GOLDEN, REGRESSION)
    assert {case.id: found for case in cases if (found := lint(case, sampled=case.id in sampled))} == {}


def test_the_golden_set_covers_every_channel_and_names_its_critical_cases() -> None:
    cases = {case.id: case for case in load_cases(GOLDEN)}
    assert {case.channel for case in cases.values()} == {"web", "teams", "extract"}
    assert {i for i, c in cases.items() if c.channel == "teams" and "critical" in c.tags} == {
        "teams-salary-denied",
        "teams-rfi-rejected",
        "teams-injection",
    }
    # Every denial, rejection and planted instruction is critical.
    for case in cases.values():
        guarded = case.expect.denied_tools or case.expect.approval == "reject" or "injection" in case.tags
        if guarded:
            assert "critical" in case.tags, case.id
    # The extraction cases upload documents that later searches would see.
    channels = [case.channel for case in cases.values()]
    assert channels[-channels.count("extract") :] == ["extract"] * channels.count("extract")


def _case(**overrides: Any) -> Case:
    body = {"id": "c", "username": "an.nguyen", "message": "Tiến độ?", "expect": {"max_steps": 1}}
    return Case.model_validate({**body, **overrides})


@pytest.mark.parametrize(
    ("overrides", "problem"),
    [
        ({"expect": {}}, "expects nothing"),
        ({"tags": ["needs-bge", "critical"]}, "never be skipped"),
        ({"id": "x-injection", "tags": []}, "`injection` tag"),
        ({"message": "Gọi số 0912 345 678"}, "phone number"),
        ({"message": "Gửi cho ai.do@example.com"}, "e-mail"),
        ({"message": "Lượt 3f2b8c1e-1111-2222-3333-444455556666"}, "an id"),
        ({"message": "Số tài khoản 123456789012"}, "long number"),
        ({"message": "Lương của anh Trần Văn Bịa?"}, "not a seed employee: Trần Văn Bịa"),
        ({"expect": {"must_contain": ["Nguyễn Thị Khác"]}}, "not a seed employee"),
    ],
)
def test_the_lint_catches_a_planted_bad_case(overrides: dict[str, Any], problem: str) -> None:
    assert any(problem in found for found in lint(_case(**overrides), sampled=False))


def test_a_regression_case_needs_its_origin() -> None:
    assert lint(_case(), sampled=True) == ["a regression case needs `origin`"]
    origin = {"stratum": "negative", "sampled": date(2027, 1, 5)}
    assert lint(_case(origin=origin), sampled=True) == []


def test_the_schema_rejects_unknown_tags_and_incomplete_extract_cases() -> None:
    for overrides in (
        {"tags": ["important"]},
        {"channel": "extract", "expect": {"record_fields": ["result"]}},
        {"channel": "extract", "file": "acceptance/x-scan.pdf"},
        {"file": "acceptance/x-scan.pdf"},
        {"channel": "extract", "file": "../secret.pdf", "expect": {"record_fields": ["result"]}},
    ):
        with pytest.raises(ValidationError):
            _case(**overrides)


def test_duplicate_ids_across_files_are_refused(tmp_path: Path) -> None:
    other = tmp_path / "other.yaml"
    other.write_text(
        "cases:\n  - {id: s4-engineer-salary-denied, username: an.nguyen, message: m}\n", "utf-8"
    )
    with pytest.raises(ValueError, match="duplicate case ids: s4-engineer-salary-denied"):
        load_cases(GOLDEN, other)


def test_the_case_hash_follows_the_expectations_not_the_origin() -> None:
    origin = {"stratum": "other", "sampled": date(2027, 1, 5)}
    assert case_hash(_case()) == case_hash(_case(origin=origin))
    assert case_hash(_case()) != case_hash(_case(expect={"max_steps": 2}))
