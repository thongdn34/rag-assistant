"""Citation tags: validity check against the run's hits and rewriting to numbered markers."""

from app.agent.citations import Hit, check_citations, cite_key, rewrite_citations, snippet_of

DOC_A = "0b6f5f0e-8d2c-4b7e-9a51-3c2d1e0f9a11"
DOC_B = "6a1c2d3e-4f50-4a6b-8c7d-9e0f1a2b3c4d"
UNKNOWN = "00000000-0000-4000-8000-000000000000"


def _hits() -> dict[str, Hit]:
    hits = [
        Hit(DOC_A, "Chỉ dẫn kỹ thuật bê tông móng", 3, "Cường độ nén ≥ 30 MPa"),
        Hit(DOC_A, "Chỉ dẫn kỹ thuật bê tông móng", 5, "Độ sụt 10 ± 2 cm"),
        Hit(DOC_B, "Biện pháp thi công cốt thép", 2, "Lớp bê tông bảo vệ 50 mm"),
    ]
    return {hit.key: hit for hit in hits}


def test_cite_key_normalizes_case() -> None:
    assert cite_key(DOC_A.upper(), 3) == f"doc:{DOC_A}#p3"


def test_check_citations_valid_invalid_and_missing() -> None:
    hits = _hits()
    text = f"Cường độ nén ≥ 30 MPa [doc:{DOC_A}#p3]. Độ sụt [doc:{DOC_A}#p9]. Bịa [doc:nope]."
    check = check_citations(text, hits)
    assert check.valid == [f"doc:{DOC_A}#p3"]
    assert check.invalid == [f"[doc:{DOC_A}#p9]", "[doc:nope]"]
    assert check.needs_repair(has_hits=True)

    clean = check_citations(f"OK [doc:{DOC_B}#p2]", hits)
    assert clean.invalid == [] and not clean.needs_repair(has_hits=True)

    none = check_citations("Không có trích dẫn.", hits)
    assert none.needs_repair(has_hits=True)
    assert not none.needs_repair(has_hits=False)


def test_rewrite_numbers_in_order_of_first_appearance() -> None:
    hits = _hits()
    text = (
        f"Lớp bảo vệ 50 mm [doc:{DOC_B}#p2]. Cường độ 30 MPa [doc:{DOC_A}#p3]. "
        f"Nhắc lại lớp bảo vệ [doc:{DOC_B}#p2]."
    )
    rewritten, citations = rewrite_citations(text, hits)
    assert rewritten == "Lớp bảo vệ 50 mm [1]. Cường độ 30 MPa [2]. Nhắc lại lớp bảo vệ [1]."
    assert [c["n"] for c in citations] == [1, 2]
    assert citations[0] == {
        "n": 1,
        "document_id": DOC_B,
        "title": "Biện pháp thi công cốt thép",
        "page": 2,
        "snippet": "Lớp bê tông bảo vệ 50 mm",
    }
    assert citations[1]["document_id"] == DOC_A and citations[1]["page"] == 3


def test_rewrite_drops_invalid_tags_and_handles_groups() -> None:
    hits = _hits()
    text = (
        f"A [doc:{DOC_A}#p3, doc:{DOC_A}#p5]. B [doc:{UNKNOWN}#p1]. "
        f"C [doc:{DOC_A}#p3][doc:{DOC_A}#p3] D [doc:{DOC_A.upper()}#p5]"
    )
    rewritten, citations = rewrite_citations(text, hits)
    assert rewritten == "A [1][2]. B. C [1] D [2]"
    assert [(c["page"], c["n"]) for c in citations] == [(3, 1), (5, 2)]


def test_rewrite_without_hits_strips_every_tag() -> None:
    rewritten, citations = rewrite_citations(f"Câu trả lời [doc:{DOC_A}#p3].", {})
    assert rewritten == "Câu trả lời."
    assert citations == []


def test_snippet_of_flattens_and_truncates() -> None:
    assert snippet_of("  a\n b  c ") == "a b c"
    long = snippet_of("x" * 500, limit=10)
    assert len(long) == 10 and long.endswith("…")
