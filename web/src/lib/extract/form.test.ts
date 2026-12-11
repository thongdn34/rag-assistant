import { describe, expect, test } from "vitest";

import type { AcceptanceRecordDraft } from "@/lib/api/types";

import { confidenceState, draftToForm, validateRecordForm } from "./form";

const DRAFT: AcceptanceRecordDraft = {
  record_no: "002/BBNT-MHC-A",
  project_code: "MHC-A",
  project_name: "Tòa nhà văn phòng Minh Họa",
  work_item: "Cốt thép dầm sàn tầng 5",
  location: "Trục C-D / 3-4",
  inspection_date: "2026-11-20",
  participants: [{ name: "Nguyễn Văn An", organization: "MHC", role: "Kỹ sư giám sát" }],
  standards: ["TCVN 4453:1995"],
  result: "dat_co_dieu_kien",
  defects: ["Thiếu con kê"],
  next_steps: null,
};

describe("confidenceState", () => {
  test("flags only fields below 0.7 with a rounded percentage", () => {
    expect(confidenceState(0.65)).toEqual({ review: true, hint: "Kiểm tra lại (65%)" });
    expect(confidenceState(0.699)).toEqual({ review: true, hint: "Kiểm tra lại (70%)" });
    expect(confidenceState(0)).toEqual({ review: true, hint: "Kiểm tra lại (0%)" });
  });

  test("shows nothing at or above the threshold or when unknown", () => {
    expect(confidenceState(0.7)).toEqual({ review: false, hint: null });
    expect(confidenceState(0.95)).toEqual({ review: false, hint: null });
    expect(confidenceState(undefined)).toEqual({ review: false, hint: null });
    expect(confidenceState(Number.NaN)).toEqual({ review: false, hint: null });
  });
});

describe("validateRecordForm", () => {
  test("a complete record validates and empty next steps become null", () => {
    const result = validateRecordForm(draftToForm(DRAFT));
    expect(result.ok).toBe(true);
    if (result.ok) {
      expect(result.record.next_steps).toBeNull();
      expect(result.record.inspection_date).toBe("2026-11-20");
    }
  });

  test("the inspection date is required to save", () => {
    const result = validateRecordForm(draftToForm({ ...DRAFT, inspection_date: null }));
    expect(result).toEqual({ ok: false, errors: { inspection_date: "Nhập ngày nghiệm thu để lưu." } });
  });

  test("rejects impossible dates, blank required fields and blank list rows", () => {
    const form = draftToForm(DRAFT);
    form.inspection_date = "2026-02-30";
    form.record_no = "  ";
    form.participants.push({ name: "", organization: "TVGS", role: "Giám sát" });
    form.standards.push("");
    const result = validateRecordForm(form);
    expect(result.ok).toBe(false);
    if (!result.ok) {
      expect(result.errors).toMatchObject({
        inspection_date: "Ngày nghiệm thu không hợp lệ.",
        record_no: "Nhập số biên bản.",
        "participants.1.name": "Nhập họ tên.",
        "standards.1": "Nhập căn cứ hoặc xoá dòng trống.",
      });
    }
  });

  test("trims values and keeps next steps", () => {
    const form = draftToForm({ ...DRAFT, next_steps: "  Bổ sung con kê  " });
    form.location = "  Trục C  ";
    const result = validateRecordForm(form);
    expect(result.ok && result.record.location).toBe("Trục C");
    expect(result.ok && result.record.next_steps).toBe("Bổ sung con kê");
  });
});
