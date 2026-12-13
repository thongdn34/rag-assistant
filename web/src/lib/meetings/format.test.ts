import { describe, expect, test } from "vitest";

import { meetingDetailSchema } from "@/lib/api/types";

import { formatClock, formatDay, validateAudioFile } from "./format";

const file = (name: string, size: number) => new File([new Uint8Array(size)], name);

describe("meeting formatting", () => {
  test("clock and day", () => {
    expect(formatClock(0)).toBe("00:00");
    expect(formatClock(75.9)).toBe("01:15");
    expect(formatDay("2026-12-05")).toBe("05/12/2026");
  });

  test("audio files", () => {
    expect(validateAudioFile(file("hop.m4a", 10))).toBeNull();
    expect(validateAudioFile(file("hop.pdf", 10))).toContain("WAV");
    expect(validateAudioFile(file("hop.wav", 0))).toBe("Tệp rỗng.");
  });

  test("detail payload of SPEC §7", () => {
    const parsed = meetingDetailSchema.parse({
      id: "m1",
      project_code: "MHC-A",
      title: "Họp",
      meeting_date: "2026-12-10",
      status: "ready",
      error: null,
      duration_s: 70.2,
      transcriber: "mock",
      decision_count: 0,
      action_count: 1,
      created_at: "2026-12-10T10:00:00+07:00",
      transcript: [{ start: 0, end: 1, text: "Xin chào" }],
      minutes: {
        summary: "Tóm tắt",
        decisions: [],
        action_items: [
          {
            task: "Đóng RFI số 2",
            owner: "anh Phúc",
            employee: { code: "NV008", full_name: "Trương Văn Phúc", title: "Kỹ sư MEP" },
            due_text: "ngày 18 tháng 12",
            due_date: "2026-12-18",
            rfis: [{ number: 2, title: "Lỗ mở", status: "open", match: "number" }],
            at: 31.3,
            notes: [],
          },
        ],
        warnings: [],
      },
    });
    expect(parsed.minutes?.action_items[0].rfis[0].number).toBe(2);
  });
});
