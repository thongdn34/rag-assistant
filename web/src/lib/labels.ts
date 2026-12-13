import type { Role } from "@/lib/api/types";

export const ROLE_LABELS: Record<Role, string> = {
  engineer: "Kỹ sư",
  hr: "Nhân sự",
  admin: "Quản trị",
};

export const DEPARTMENT_LABELS: Record<string, string> = {
  construction: "Khối Thi công",
  hr: "Phòng Nhân sự",
  it: "Phòng CNTT",
};

export const departmentLabel = (code: string) => DEPARTMENT_LABELS[code] ?? code;

export const ACL_GROUP_LABELS: Record<string, string> = {
  "all-staff": "Toàn công ty",
  "project-MHC-A": "Dự án MHC-A",
  "project-MHC-B": "Dự án MHC-B",
  "hr-confidential": "Nhân sự – mật",
};

/** Every document ACL group (SPEC §6), in display order. */
export const ACL_GROUPS = Object.keys(ACL_GROUP_LABELS);

export const aclGroupLabel = (group: string) => ACL_GROUP_LABELS[group] ?? group;

/** Groups whose documents the user may read (mirrors `readable_acl_groups`: admin reads all). */
export function readableAclGroups(role: Role, aclGroups: readonly string[]): string[] {
  if (role === "admin") return [...new Set([...ACL_GROUPS, ...aclGroups])];
  return [...aclGroups];
}

export const DOC_TYPE_LABELS: Record<string, string> = {
  spec: "Chỉ dẫn kỹ thuật",
  method_statement: "Biện pháp thi công",
  policy: "Quy chế/chính sách",
  notice: "Thông báo",
  plan: "Kế hoạch",
  acceptance_record: "Biên bản nghiệm thu",
  contract: "Hợp đồng thầu phụ",
  contract_template: "Mẫu hợp đồng",
  other: "Khác",
};

export const docTypeLabel = (type: string) => DOC_TYPE_LABELS[type] ?? type;

/** Vietnamese tool labels (mirrors `backend/app/policy/tools.py`). */
export const TOOL_LABELS: Record<string, string> = {
  "docs.search": "Tìm kiếm tài liệu",
  "docs.get_page": "Xem trang tài liệu",
  "docs.compare_contract": "So sánh hợp đồng với mẫu",
  "hr.directory": "Tra cứu danh bạ nhân viên",
  "hr.my_leave_balance": "Xem số ngày phép còn lại",
  "hr.submit_leave_request": "Gửi đơn xin nghỉ phép",
  "hr.get_salary": "Xem thông tin lương",
  "project.get_project": "Xem thông tin dự án",
  "project.list_rfis": "Xem danh sách RFI",
  "project.create_rfi": "Tạo RFI",
  "project.get_progress": "Xem tiến độ dự án",
  "project.get_meeting_minutes": "Xem biên bản họp",
  "project.save_acceptance_record": "Lưu biên bản nghiệm thu",
  "extract.acceptance_record": "Trích xuất biên bản nghiệm thu",
  "erp.draft_timesheet": "Điền nháp phiếu chấm công trên ERP",
  "erp.submit_timesheet": "Gửi phiếu chấm công lên ERP",
  "erp.draft_requisition": "Điền nháp phiếu đề nghị vật tư trên ERP",
  "erp.submit_requisition": "Gửi phiếu đề nghị vật tư lên ERP",
};

export const toolLabel = (tool: string) => TOOL_LABELS[tool] ?? tool;

/** Status line shown while a tool runs. */
export function toolActivity(tool: string): string {
  if (tool === "docs.search") return "Đang tìm kiếm tài liệu…";
  if (tool === "docs.get_page") return "Đang đọc tài liệu…";
  if (tool === "docs.compare_contract") return "Đang so sánh hợp đồng…";
  if (tool.startsWith("project.")) return "Đang tra cứu dữ liệu dự án…";
  if (tool.startsWith("hr.")) return "Đang tra cứu dữ liệu nhân sự…";
  if (tool.startsWith("extract.")) return "Đang trích xuất biên bản…";
  if (tool.startsWith("erp.draft_")) return "Đang điền phiếu trên ERP…";
  if (tool.startsWith("erp.submit_")) return "Đang gửi phiếu lên ERP…";
  return "Đang xử lý…";
}

const ARG_LABELS: Record<string, string> = {
  project_code: "Dự án",
  title: "Tiêu đề",
  description: "Mô tả",
  due_date: "Hạn trả lời",
  from_date: "Từ ngày",
  to_date: "Đến ngày",
  reason: "Lý do",
  meeting_id: "Biên bản",
  draft_id: "Bản nháp",
  employee_code: "Mã nhân viên",
  work_date: "Ngày công",
  hours: "Số giờ",
  task: "Công việc",
  material_code: "Mã vật tư",
  quantity: "Số lượng",
  needed_by: "Ngày cần hàng",
  note: "Ghi chú",
};

export const argLabel = (key: string) => ARG_LABELS[key] ?? key;

/** Display value of a tool argument: strings as-is, other values as compact JSON. */
export function argValue(value: unknown): string {
  if (typeof value === "string") return value;
  if (value === null || value === undefined) return "—";
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return JSON.stringify(value);
}

/** Tool args as a humanized key/value list (approval card). */
export function humanizeArgs(args: Record<string, unknown>): { key: string; label: string; value: string }[] {
  return Object.entries(args).map(([key, value]) => ({ key, label: argLabel(key), value: argValue(value) }));
}

/** Run statuses (SPEC §5 `runs.status`). */
export const RUN_STATUS_LABELS: Record<string, string> = {
  running: "Đang chạy",
  awaiting_approval: "Chờ duyệt",
  completed: "Hoàn thành",
  failed: "Lỗi",
  denied: "Bị chặn",
};

export const runStatusLabel = (status: string) => RUN_STATUS_LABELS[status] ?? status;

/** Audit events (SPEC §5 `audit_log.event`). */
export const AUDIT_EVENT_LABELS: Record<string, string> = {
  login: "Đăng nhập",
  tool_call: "Gọi công cụ",
  tool_denied: "Bị từ chối",
  approval: "Phê duyệt",
  upload: "Tải lên",
  admin_action: "Quản trị",
  budget_block: "Chặn ngân sách",
  access_denied: "Chặn truy cập",
};

export const auditEventLabel = (event: string) => AUDIT_EVENT_LABELS[event] ?? event;

export const AUDIT_SOURCE_LABELS: Record<string, string> = { api: "API", mcp: "MCP" };

/** Browser agent runs (SPEC §5 `erp_runs`). */
export const ERP_KIND_LABELS: Record<string, string> = {
  timesheet: "Chấm công",
  requisition: "Đề nghị vật tư",
};
export const ERP_ACTION_LABELS: Record<string, string> = { draft: "Điền nháp", submit: "Gửi" };
export const ERP_STATUS_LABELS: Record<string, string> = {
  running: "Đang chạy",
  drafted: "Đã điền nháp",
  submitted: "Đã ghi",
  failed: "Không gửi được",
  unknown: "Chưa rõ kết quả",
};

/** Demo users, for admin filters (SPEC §6). */
export const DEMO_USERNAMES = ["an.nguyen", "lan.tran", "minh.le"] as const;
