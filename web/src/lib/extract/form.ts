import { z } from "zod";

import { acceptanceResultSchema, type AcceptanceRecordDraft, type AcceptanceResult } from "@/lib/api/types";

/** Below this confidence a field is flagged "kiểm tra lại" (SPEC §7). */
export const LOW_CONFIDENCE = 0.7;

export const RESULT_LABELS: Record<AcceptanceResult, string> = {
  dat: "Đạt",
  khong_dat: "Không đạt",
  dat_co_dieu_kien: "Đạt có điều kiện",
};

export type FieldState = { review: true; hint: string } | { review: false; hint: null };

/** Confidence → field state: only low-confidence fields are marked (no noise for the rest). */
export function confidenceState(confidence: number | undefined | null): FieldState {
  if (typeof confidence !== "number" || Number.isNaN(confidence) || confidence >= LOW_CONFIDENCE) {
    return { review: false, hint: null };
  }
  const pct = Math.round(Math.min(1, Math.max(0, confidence)) * 100);
  return { review: true, hint: `Kiểm tra lại (${pct}%)` };
}

/** Editable form state: plain strings for inputs (empty = not filled). */
export type RecordForm = {
  record_no: string;
  project_code: string;
  project_name: string;
  work_item: string;
  location: string;
  inspection_date: string;
  participants: { name: string; organization: string; role: string }[];
  standards: string[];
  result: AcceptanceResult;
  defects: string[];
  next_steps: string;
};

export function draftToForm(record: AcceptanceRecordDraft): RecordForm {
  return {
    record_no: record.record_no,
    project_code: record.project_code,
    project_name: record.project_name,
    work_item: record.work_item,
    location: record.location,
    inspection_date: record.inspection_date ?? "",
    participants: record.participants.map((p) => ({ ...p })),
    standards: [...record.standards],
    result: record.result,
    defects: [...record.defects],
    next_steps: record.next_steps ?? "",
  };
}

const required = (message: string) => z.string().trim().min(1, message);

/** ISO `YYYY-MM-DD` that is a real calendar date. */
const isoDate = z
  .string()
  .trim()
  .min(1, "Nhập ngày nghiệm thu để lưu.")
  .refine((value) => {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
    const date = new Date(`${value}T00:00:00Z`);
    return !Number.isNaN(date.getTime()) && date.toISOString().slice(0, 10) === value;
  }, "Ngày nghiệm thu không hợp lệ.");

/** Mirrors the backend `AcceptanceRecord` (complete record, required to save). */
export const recordFormSchema = z.object({
  record_no: required("Nhập số biên bản."),
  project_code: required("Chọn dự án."),
  project_name: required("Nhập tên dự án."),
  work_item: required("Nhập hạng mục."),
  location: required("Nhập vị trí."),
  inspection_date: isoDate,
  participants: z.array(
    z.object({
      name: required("Nhập họ tên."),
      organization: required("Nhập đơn vị."),
      role: required("Nhập vai trò."),
    }),
  ),
  standards: z.array(required("Nhập căn cứ hoặc xoá dòng trống.")),
  result: acceptanceResultSchema,
  defects: z.array(required("Nhập nội dung hoặc xoá dòng trống.")),
  next_steps: z
    .string()
    .trim()
    .transform((value) => (value ? value : null)),
});

export type SaveableRecord = z.output<typeof recordFormSchema>;

/** Validation errors keyed by dotted path (`participants.0.name`); first message per path. */
export type FormErrors = Record<string, string>;

export function validateRecordForm(
  form: RecordForm,
): { ok: true; record: SaveableRecord } | { ok: false; errors: FormErrors } {
  const parsed = recordFormSchema.safeParse(form);
  if (parsed.success) return { ok: true, record: parsed.data };
  const errors: FormErrors = {};
  for (const issue of parsed.error.issues) {
    const key = issue.path.map(String).join(".");
    errors[key] ??= issue.message;
  }
  return { ok: false, errors };
}
