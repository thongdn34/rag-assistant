"""Registry of every agent/MCP tool with its canonical `server.tool` name (SPEC §6)."""

from dataclasses import dataclass
from typing import Literal

ToolServer = Literal["docs", "hr", "project", "extract", "erp"]


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    server: ToolServer
    write: bool
    requires_approval: bool
    label_vi: str
    project_scoped: bool = False
    """True when the tool takes a `project_code` that must pass `can_access_project`."""


def _spec(
    name: str,
    label_vi: str,
    *,
    write: bool = False,
    requires_approval: bool = False,
    project_scoped: bool = False,
) -> ToolSpec:
    server, _, _ = name.partition(".")
    if server not in ("docs", "hr", "project", "extract", "erp"):
        raise ValueError(f"unknown tool server in {name!r}")
    return ToolSpec(
        name=name,
        server=server,
        write=write,
        requires_approval=requires_approval,
        label_vi=label_vi,
        project_scoped=project_scoped,
    )


TOOLS: dict[str, ToolSpec] = {
    spec.name: spec
    for spec in (
        _spec("docs.search", "Tìm kiếm tài liệu"),
        _spec("docs.get_page", "Xem trang tài liệu"),
        _spec("docs.compare_contract", "So sánh hợp đồng với mẫu"),
        _spec("hr.directory", "Tra cứu danh bạ nhân viên"),
        _spec("hr.my_leave_balance", "Xem số ngày phép còn lại"),
        _spec("hr.submit_leave_request", "Gửi đơn xin nghỉ phép", write=True, requires_approval=True),
        _spec("hr.get_salary", "Xem thông tin lương"),
        _spec("project.get_project", "Xem thông tin dự án", project_scoped=True),
        _spec("project.list_rfis", "Xem danh sách RFI", project_scoped=True),
        _spec("project.create_rfi", "Tạo RFI", write=True, requires_approval=True, project_scoped=True),
        _spec("project.get_progress", "Xem tiến độ dự án", project_scoped=True),
        _spec("project.get_meeting_minutes", "Xem biên bản họp", project_scoped=True),
        _spec(
            "project.save_acceptance_record",
            "Lưu biên bản nghiệm thu",
            write=True,
            requires_approval=True,
            project_scoped=True,
        ),
        _spec("extract.acceptance_record", "Trích xuất biên bản nghiệm thu"),
        # Browser agent on the ERP: a draft fills the web form and stops; only a submit saves, after approval.
        _spec("erp.draft_timesheet", "Điền nháp phiếu chấm công trên ERP", project_scoped=True),
        _spec(
            "erp.submit_timesheet",
            "Gửi phiếu chấm công lên ERP",
            write=True,
            requires_approval=True,
            project_scoped=True,
        ),
        _spec("erp.draft_requisition", "Điền nháp phiếu đề nghị vật tư trên ERP", project_scoped=True),
        _spec(
            "erp.submit_requisition",
            "Gửi phiếu đề nghị vật tư lên ERP",
            write=True,
            requires_approval=True,
            project_scoped=True,
        ),
    )
}

TOOL_NAMES: tuple[str, ...] = tuple(TOOLS)


def get_tool(name: str) -> ToolSpec | None:
    return TOOLS.get(name)
