import pytest

from app.policy import UserContext, can_access_project, can_read_document, readable_project_codes
from tests.factories import ADMIN, ENGINEER, HR


def test_readable_project_codes() -> None:
    assert readable_project_codes(ENGINEER) == ("MHC-A",)
    assert readable_project_codes(HR) == ()
    assert readable_project_codes(ADMIN) is None  # every project


@pytest.mark.parametrize("ctx", [ENGINEER, HR, ADMIN])
@pytest.mark.parametrize("project", ["MHC-A", "MHC-B", "MHC-Z"])
def test_project_codes_agree_with_can_access_project(ctx: UserContext, project: str) -> None:
    codes = readable_project_codes(ctx)
    assert (codes is None or project in codes) == can_access_project(ctx, project)


@pytest.mark.parametrize(
    ("ctx", "acl_group", "project_code", "expected"),
    [
        (ENGINEER, "project-MHC-A", "MHC-A", True),
        (ENGINEER, "all-staff", None, True),
        (ENGINEER, "project-MHC-B", "MHC-B", False),
        (ENGINEER, "hr-confidential", None, False),
        (ENGINEER, "all-staff", "MHC-B", False),  # readable group, foreign project
        (HR, "all-staff", None, True),
        (HR, "hr-confidential", None, True),
        (HR, "all-staff", "MHC-A", False),  # HR never sees project documents
        (HR, "project-MHC-A", "MHC-A", False),
        (ADMIN, "hr-confidential", None, True),
        (ADMIN, "project-MHC-B", "MHC-B", True),
    ],
)
def test_can_read_document(
    ctx: UserContext, acl_group: str, project_code: str | None, expected: bool
) -> None:
    assert can_read_document(ctx, acl_group=acl_group, project_code=project_code) is expected
