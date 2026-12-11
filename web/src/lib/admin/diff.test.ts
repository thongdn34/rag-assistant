import { describe, expect, test } from "vitest";

import { classifyDiff } from "./diff";

describe("classifyDiff", () => {
  test("classifies headers, hunks, additions, removals and context", () => {
    const diff = [
      "--- v1",
      "+++ v2",
      "@@ -1,3 +1,3 @@",
      " 1. Tìm chỉ dẫn",
      "-2. Xem RFI",
      "+2. Kiểm tra RFI trùng",
      "",
    ].join("\n");
    expect(classifyDiff(diff).map((line) => line.kind)).toEqual([
      "meta",
      "meta",
      "hunk",
      "context",
      "remove",
      "add",
      "context",
    ]);
    expect(classifyDiff(diff)[5].text).toBe("+2. Kiểm tra RFI trùng");
  });

  test("empty diff has no lines", () => {
    expect(classifyDiff("")).toEqual([]);
  });
});
