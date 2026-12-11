import { describe, expect, test } from "vitest";

import { findSnippetRange } from "./highlight";

const PAGE = "9. Tiêu chí nghiệm thu bê tông móng\nBê tông móng được nghiệm thu khi đồng thời\nthỏa mãn các tiêu chí trong Bảng 5.";

describe("findSnippetRange", () => {
  test("matches across collapsed whitespace and ellipses", () => {
    const range = findSnippetRange(PAGE, "…Bê tông móng được nghiệm thu khi đồng thời thỏa mãn…");
    expect(range).not.toBeNull();
    const [start, end] = range!;
    expect(PAGE.slice(start, end)).toBe("Bê tông móng được nghiệm thu khi đồng thời\nthỏa mãn");
  });

  test("falls back to the longest run of words", () => {
    const range = findSnippetRange(PAGE, "…óng được nghiệm thu khi đồng thời thỏa mãn XYZ khác hẳn…");
    expect(range).not.toBeNull();
    expect(PAGE.slice(...range!)).toBe("được nghiệm thu khi đồng thời\nthỏa mãn");
  });

  test("null when nothing matches", () => {
    expect(findSnippetRange(PAGE, "hoàn toàn không liên quan gì cả")).toBeNull();
  });
});
