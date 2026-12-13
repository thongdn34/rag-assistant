"""Deterministic clause segmentation, pairing and the reporting rule (no database, no model)."""

from pathlib import Path

import pypdfium2 as pdfium

from app.contracts.schema import ClauseJudgement
from app.contracts.segment import Clause, Pair, Part, pair_clauses, segment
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


def test_renumbering_and_retitling_are_not_differences() -> None:
    template = [_clause(1, "An toàn", "Đội mũ."), _clause(2, "Tranh chấp", "Đưa ra Tòa án có thẩm quyền.")]
    contract = [_clause(1, "Giải quyết bất đồng", "Đưa ra Tòa án có thẩm quyền.")]
    assert [pair.status for pair in pair_clauses(template, contract)] == ["missing", "same"]


def test_a_harmless_verdict_cannot_hide_a_changed_figure() -> None:
    harmless = ClauseJudgement(key="c1", deviates=False, severity="low", explanation="Không sao.")
    before, after = (_clause(1, "Thanh toán", f"Trong {days} ngày.") for days in (30, 45))
    pair = Pair("changed", before, after)
    finding = _finding(pair, harmless)
    assert finding is not None and finding.severity == "medium"
    wording = Pair("changed", _clause(1, "Giá", "Giá cố định."), _clause(1, "Giá", "Đơn giá cố định."))
    assert _finding(wording, harmless) is None
    assert _finding(Pair("missing", _clause(1, "An toàn", "Đội mũ."), None), harmless) is not None
