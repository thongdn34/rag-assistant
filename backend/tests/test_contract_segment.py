"""Deterministic clause segmentation, pairing and the reporting rule (no database, no model)."""

from pathlib import Path

import pypdfium2 as pdfium
import pytest

from app.contracts.schema import ClauseJudgement
from app.contracts.segment import Clause, Pair, Part, pair_clauses, running_lines, segment
from app.contracts.service import _finding  # pyright: ignore[reportPrivateUsage]
from tests.test_generate_docs import SEED_DIR

HEADER = "CÔNG TY CP XÂY DỰNG MINH HỌA Mã tài liệu: X-01"


def _pages(path: Path) -> list[tuple[int, str]]:
    pdf = pdfium.PdfDocument(str(path))
    try:
        return [(i + 1, pdf[i].get_textpage().get_text_range()) for i in range(len(pdf))]
    finally:
        pdf.close()


def test_seed_subcontract_differs_from_the_template_only_where_intended() -> None:
    template = segment(_pages(SEED_DIR / "subcontract-template.pdf"))
    contract = segment(_pages(SEED_DIR / "subcontract-mhc-a-painting.pdf"))
    assert [c.number for c in template] == list(range(1, 13))
    assert not any("MINH HỌA" in part.text or "ĐẠI DIỆN" in part.text for c in contract for part in c.parts)

    differences = {
        (pair.contract or pair.template).title: pair.status  # pyright: ignore[reportOptionalMemberAccess]
        for pair in pair_clauses(template, contract)
        if pair.status != "same"
    }
    assert differences == {
        "Thanh toán": "changed",
        "Tiền giữ lại bảo hành": "changed",
        "Phạt chậm tiến độ": "changed",
        "Bảo hành": "changed",
        "An toàn lao động và vệ sinh môi trường": "missing",
        "Điều chỉnh đơn giá": "added",
    }


def test_clause_keeps_its_pages_and_drops_running_lines() -> None:
    pages = [
        (1, f"{HEADER}\nLời nói đầu\nĐiều 1. Thanh toán\n1.1 Trả trong 30\nTrang 1/2"),
        (2, f"{HEADER}\nngày.\nĐiều 2: Bảo hành\n2.1 Bảo hành 24 tháng.\nTrang 2/2"),
    ]
    first, second = segment(pages)
    assert [part.page for part in first.parts] == [1, 2]
    assert first.body == "Trả trong 30 ngày."
    assert (second.title, second.page) == ("Bảo hành", 2)


def _clause(number: int, title: str, body: str) -> Clause:
    return Clause(number, title, (Part(1, f"Điều {number}. {title}\n{number}.1 {body}"),))


def test_renumbering_is_not_a_difference_and_a_retitled_clause_is_still_paired() -> None:
    template = [_clause(1, "An toàn", "Đội mũ."), _clause(2, "Tranh chấp", "Đưa ra Tòa án có thẩm quyền.")]
    renumbered = [_clause(1, "TRANH CHẤP.", "Đưa ra Tòa án có thẩm quyền.")]
    assert [pair.status for pair in pair_clauses(template, renumbered)] == ["missing", "same"]
    # A new heading goes to the judge: the heading may be where the clause says something.
    retitled = [_clause(1, "Giải quyết bất đồng", "Đưa ra Tòa án có thẩm quyền.")]
    missing, changed = pair_clauses(template, retitled)
    assert (missing.status, changed.status) == ("missing", "changed")
    harmless = ClauseJudgement(key="c2", deviates=False, severity="low", explanation="Không sao.")
    assert _finding(changed, harmless) is None


@pytest.mark.parametrize(
    ("template_amount", "contract_amount", "status"),
    [
        ("500.000.000", "5.000.000.000", "changed"),
        ("500.000.000", "500.000.000", "same"),
    ],
)
def test_an_amount_that_starts_a_wrapped_line_is_compared(
    template_amount: str, contract_amount: str, status: str
) -> None:
    def clause(amount: str) -> list[Clause]:
        return segment([(1, f"Điều 5. Tạm ứng\n5.1 Bên A tạm ứng số tiền\n{amount} đồng sau khi ký.")])

    (pair,) = pair_clauses(clause(template_amount), clause(contract_amount))
    assert pair.status == status
    assert pair.contract is not None
    assert pair.contract.body == f"Bên A tạm ứng số tiền {contract_amount} đồng sau khi ký."


@pytest.mark.parametrize(
    ("template", "contract"),
    [
        ("Điều 5. Bên A giữ lại 5% mỗi đợt.", "Điều 5. Bên A giữ lại 10% mỗi đợt."),
        (
            "Điều 5. Tiền giữ lại 5%\nHoàn trả sau bảo hành.",
            "Điều 5. Tiền giữ lại 10%\nHoàn trả sau bảo hành.",
        ),
        ("Điều 5. Bên B chịu chi phí sửa chữa.", "Điều 5. Bên A chịu chi phí sửa chữa."),
    ],
)
def test_the_heading_line_is_compared(template: str, contract: str) -> None:
    (pair,) = pair_clauses(segment([(1, template)]), segment([(1, contract)]))
    assert pair.status == "changed"
    harmless = ClauseJudgement(key="c1", deviates=False, severity="low", explanation="Không sao.")
    assert (_finding(pair, harmless) is not None) is ("%" in template)


def test_two_clauses_without_a_body_are_not_paired_unless_alike() -> None:
    template = segment([(1, "Điều 1. Bên B mua bảo hiểm cho công nhân.")])
    contract = segment([(1, "Điều 1. Giá được tăng khi vật liệu đắt lên.")])
    assert [pair.status for pair in pair_clauses(template, contract)] == ["missing", "added"]


def test_only_real_running_lines_are_left_out_and_they_are_listed() -> None:
    footer = "Bên A thanh toán trước 100% giá trị hợp đồng."
    pages = [
        (1, f"Điều 1. Giá\nđơn giá cố định.\na\n{footer}\nb\nc\nd\nPhạt 5 ngày\n{footer}\nTrang 1/2"),
        (2, f"Điều 2. Bảo hành\ne\nf\ng\nh\nPhạt 7 ngày\n{footer}\nTrang 2/2"),
    ]
    assert set(running_lines(pages).values()) == {footer, "Trang 1/2"}
    first, second = segment(pages)
    # Left out at the page edge, kept in the middle of a page.
    assert first.body.count(footer) == 1 and footer not in second.body
    # Digits are compared exactly, so two different lines are not taken for a footer.
    assert "Phạt 5 ngày" in first.body and "Phạt 7 ngày" in second.body


def test_page_numbers_do_not_hide_a_footer() -> None:
    pages = [(n, f"Điều {n}. Mục\nnội dung {n}\nTài liệu nội bộ Trang {n}/2\n- {n} -") for n in (1, 2)]
    assert [c.body for c in segment(pages)] == ["nội dung 1", "nội dung 2"]


def test_a_harmless_verdict_cannot_hide_a_changed_figure() -> None:
    harmless = ClauseJudgement(key="c1", deviates=False, severity="low", explanation="Không sao.")
    before, after = (_clause(1, "Thanh toán", f"Trong {days} ngày.") for days in (30, 45))
    pair = Pair("changed", before, after)
    finding = _finding(pair, harmless)
    assert finding is not None and finding.severity == "medium"
    wording = Pair("changed", _clause(1, "Giá", "Giá cố định."), _clause(1, "Giá", "Đơn giá cố định."))
    assert _finding(wording, harmless) is None
    assert _finding(Pair("missing", _clause(1, "An toàn", "Đội mũ."), None), harmless) is not None
