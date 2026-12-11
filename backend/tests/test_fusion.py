from app.search import make_snippet, query_terms, rrf_fuse


def test_rrf_scores_and_order() -> None:
    fused = rrf_fuse([["a", "b", "c"], ["c", "a", "d"]], k=60)
    assert [f.key for f in fused] == ["a", "c", "b", "d"]
    by_key = {f.key: f for f in fused}
    assert by_key["a"].ranks == (1, 2)
    assert by_key["d"].ranks == (None, 3)
    assert abs(by_key["a"].score - (1 / 61 + 1 / 62)) < 1e-12
    assert abs(by_key["c"].score - (1 / 63 + 1 / 61)) < 1e-12


def test_rrf_both_lists_beat_single_top_rank() -> None:
    # Ranked 5th in both lists beats 1st in one list only (k=60): 2/65 > 1/61.
    vector = ["v1", "x2", "x3", "x4", "both"]
    text = ["t1", "y2", "y3", "y4", "both"]
    assert rrf_fuse([vector, text])[0].key == "both"


def test_rrf_ties_are_deterministic() -> None:
    fused = rrf_fuse([["a", "b"], ["b", "a"]])
    assert fused[0].score == fused[1].score
    assert [f.key for f in fused] == ["a", "b"]  # tie → first appearance
    assert rrf_fuse([[], []]) == []
    assert [f.key for f in rrf_fuse([["a", "a", "b"]])] == ["a", "b"]


def test_query_terms_fold_accents() -> None:
    assert query_terms("Độ SỤT bê tông, độ sụt?") == ["do", "sut", "be", "tong"]


def test_snippet_centres_on_terms() -> None:
    filler = "Nội dung không liên quan đến câu hỏi. " * 30
    text = f"{filler}Độ sụt của hỗn hợp bê tông tại hiện trường: 12±2 cm. {filler}"
    snippet = make_snippet(text, "do sut be tong", width=300)
    assert "Độ sụt của hỗn hợp bê tông" in snippet
    assert snippet.startswith("…") and snippet.endswith("…")
    assert len(snippet) <= 302
    assert "\n" not in make_snippet("dòng một\ndòng hai", "dòng")


def test_snippet_without_hits_takes_the_start() -> None:
    text = "Mở đầu tài liệu. " + "x" * 400
    snippet = make_snippet(text, "không có", width=100)
    assert snippet.startswith("Mở đầu tài liệu.") and snippet.endswith("…")
