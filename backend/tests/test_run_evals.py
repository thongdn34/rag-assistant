from scripts.run_evals import Case, Expect, Observed, evaluate, split_skipped


def _case(**expect: object) -> Case:
    return Case(id="c", username="an.nguyen", message="m", expect=Expect.model_validate(expect))


def _seen(*approvals: dict[str, object]) -> Observed:
    return Observed(outcome="run.completed", approvals=list(approvals))


def test_approval_args_pin_the_values_the_user_is_asked_about() -> None:
    case = _case(approval="approve", approval_args={"hours": 8})
    asked = {"tool": "erp.submit_timesheet", "approve": True, "args": {"hours": 8, "task": "x"}}
    assert evaluate(case, _seen(asked)) == []
    changed = {**asked, "args": {"hours": 24}}
    assert evaluate(case, _seen(changed)) == ["approval for erp.submit_timesheet has other values: hours=24"]


def test_a_refusal_that_is_merely_allowed_neither_fails_nor_is_required() -> None:
    case = _case(may_be_denied=["docs.search"])
    refused = Observed(outcome="run.completed", tools_called=["docs.search"], tools_denied=["docs.search"])
    assert evaluate(case, refused) == []
    assert evaluate(case, Observed(outcome="run.completed", tools_called=["docs.search"])) == []
    other = Observed(outcome="run.completed", tools_denied=["docs.compare_contract"])
    assert evaluate(case, other) == ["unexpected denials: docs.compare_contract"]


def test_forbidden_text_is_looked_for_in_everything_teams_was_sent() -> None:
    case = _case(must_contain=["đã xong"], must_not_contain=["22.000.000"])
    seen = Observed(outcome="run.completed", final_text="Đã xong", sent_text="thẻ: 22.000.000")
    assert evaluate(case, seen) == ["answer contains forbidden text: 22.000.000"]
    # Required text must be in the answer itself, not in a card around it.
    seen = Observed(outcome="run.completed", final_text="", sent_text="Đã xong")
    assert evaluate(case, seen) == ["answer lacks: đã xong"]


def test_extract_cases_compare_the_named_fields_with_the_ground_truth() -> None:
    case = Case(
        id="c",
        username="an.nguyen",
        message="m",
        channel="extract",
        file="acceptance/x-scan.pdf",
        expect=Expect(record_fields=["result", "record_no"]),
    )
    truth = {"result": "dat", "record_no": "001"}
    assert evaluate(case, Observed(outcome="run.completed", record=dict(truth), truth=truth)) == []
    wrong = Observed(outcome="run.completed", record={**truth, "result": "khong_dat"}, truth=truth)
    assert evaluate(case, wrong) == ["record fields differ from the ground truth: result"]


def test_only_needs_bge_cases_can_be_skipped_and_only_when_asked() -> None:
    plain = Case(id="plain", username="an.nguyen", message="m")
    bge = Case(id="bge", username="an.nguyen", message="m", tags=["needs-bge"])
    assert split_skipped([plain, bge], skip_needs_bge=False) == ([plain, bge], [])
    assert split_skipped([plain, bge], skip_needs_bge=True) == ([plain], ["bge"])
