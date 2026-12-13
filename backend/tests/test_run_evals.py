from scripts.run_evals import Case, Expect, Observed, evaluate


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
