import { describe, expect, test } from "vitest";

import { argValue, humanizeArgs, readableAclGroups, toolActivity, toolLabel } from "./labels";

describe("humanizeArgs", () => {
  test("labels known keys and keeps others as-is", () => {
    expect(
      humanizeArgs({
        project_code: "MHC-A",
        title: "Sai lệch",
        description: "Mô tả",
        due_date: "2026-12-18",
        from_date: "2026-12-20",
        to_date: "2026-12-21",
        reason: "Việc riêng",
        priority: 2,
        tags: ["a", "b"],
        extra: null,
      }),
    ).toEqual([
      { key: "project_code", label: "Dự án", value: "MHC-A" },
      { key: "title", label: "Tiêu đề", value: "Sai lệch" },
      { key: "description", label: "Mô tả", value: "Mô tả" },
      { key: "due_date", label: "Hạn trả lời", value: "2026-12-18" },
      { key: "from_date", label: "Từ ngày", value: "2026-12-20" },
      { key: "to_date", label: "Đến ngày", value: "2026-12-21" },
      { key: "reason", label: "Lý do", value: "Việc riêng" },
      { key: "priority", label: "priority", value: "2" },
      { key: "tags", label: "tags", value: '["a","b"]' },
      { key: "extra", label: "extra", value: "—" },
    ]);
  });

  test("argValue", () => {
    expect(argValue(true)).toBe("true");
    expect(argValue({ a: 1 })).toBe('{"a":1}');
  });
});

describe("tool labels", () => {
  test("labels and activity lines", () => {
    expect(toolLabel("project.create_rfi")).toBe("Tạo RFI");
    expect(toolLabel("x.unknown")).toBe("x.unknown");
    expect(toolActivity("docs.search")).toBe("Đang tìm kiếm tài liệu…");
    expect(toolActivity("docs.get_page")).toBe("Đang đọc tài liệu…");
    expect(toolActivity("docs.compare_contract")).toBe("Đang so sánh hợp đồng…");
    expect(toolLabel("project.get_meeting_minutes")).toBe("Xem biên bản họp");
    expect(toolLabel("erp.submit_timesheet")).toBe("Gửi phiếu chấm công lên ERP");
    expect(toolActivity("erp.draft_requisition")).toBe("Đang điền phiếu trên ERP…");
    expect(toolActivity("erp.submit_requisition")).toBe("Đang gửi phiếu lên ERP…");
    expect(humanizeArgs({ hours: 8, material_code: "XM-PCB40" }).map((a) => a.label)).toEqual([
      "Số giờ",
      "Mã vật tư",
    ]);
    expect(toolActivity("project.list_rfis")).toBe("Đang tra cứu dữ liệu dự án…");
    expect(toolActivity("hr.get_salary")).toBe("Đang tra cứu dữ liệu nhân sự…");
    expect(toolActivity("extract.acceptance_record")).toBe("Đang trích xuất biên bản…");
  });

  test("readable ACL groups", () => {
    expect(readableAclGroups("engineer", ["all-staff", "project-MHC-A"])).toEqual(["all-staff", "project-MHC-A"]);
    expect(readableAclGroups("admin", [])).toEqual(["all-staff", "project-MHC-A", "project-MHC-B", "hr-confidential"]);
  });
});
