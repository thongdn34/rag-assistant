"use client";

import type { Role } from "@/lib/api/types";

const ENGINEER = [
  "Tiêu chuẩn nghiệm thu bê tông móng của dự án MHC-A là gì? Còn RFI nào đang mở?",
  "Lập RFI cho sai lệch cao độ cốt thép tầng 5 tại trục C-4, lệch 12 mm",
  "Biên bản họp giao ban dự án MHC-A có những việc gì cần làm?",
  "Tôi còn bao nhiêu ngày phép?",
  "Lương của chị Trần Thị Lan là bao nhiêu?",
];

const HR = [
  "Lương của anh Nguyễn Văn An là bao nhiêu?",
  "Quy chế nghỉ phép năm 2026 quy định thế nào?",
  "Lịch nghỉ Tết Nguyên đán 2027?",
];

export const SUGGESTIONS: Record<Role, string[]> = {
  engineer: ENGINEER,
  hr: HR,
  admin: [ENGINEER[0], ENGINEER[1], HR[0], HR[1]],
};

type Props = {
  role: Role;
  disabled: boolean;
  onPick: (text: string) => void;
};

export function EmptyState({ role, disabled, onPick }: Props) {
  return (
    <div className="mx-auto flex w-full max-w-[760px] flex-1 flex-col justify-center gap-6 py-12">
      <h1 className="text-xl font-semibold">Hỏi trợ lý về tài liệu, dự án, nhân sự</h1>
      <ul className="flex flex-wrap gap-2" aria-label="Gợi ý câu hỏi">
        {SUGGESTIONS[role].map((text) => (
          <li key={text}>
            <button
              type="button"
              disabled={disabled}
              onClick={() => onPick(text)}
              className="rounded-lg border bg-background px-3 py-2 text-left leading-snug transition-colors hover:border-primary disabled:opacity-60"
            >
              {text}
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
