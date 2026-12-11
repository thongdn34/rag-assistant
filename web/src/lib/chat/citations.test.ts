import { describe, expect, test } from "vitest";

import { citationFromHref, linkCitationMarkers, parseCitationMarkers, stripDocTags } from "./citations";

describe("citation markers", () => {
  test("parses markers in order of first appearance, ignoring code", () => {
    expect(parseCitationMarkers("A [2] b [1][2] `[3]`\n```\n[4]\n```\n[5]")).toEqual([2, 1, 5]);
  });

  test("links known markers, including adjacent ones", () => {
    expect(linkCitationMarkers("Bê tông B30 [1][2]. Xem [3].", new Set([1, 2]))).toBe(
      "Bê tông B30 [1](#cite-1)[2](#cite-2). Xem [3].",
    );
  });

  test("leaves links, reference definitions and code alone", () => {
    const text = "[1](http://x) `[1]` [1]: http://y\n```\n[1]\n```";
    expect(linkCitationMarkers(text, new Set([1]))).toBe(text);
  });

  test("href round trip", () => {
    expect(citationFromHref("#cite-12")).toBe(12);
    expect(citationFromHref("https://example.com")).toBeNull();
    expect(citationFromHref(undefined)).toBeNull();
  });

  test("strips raw doc tags from streamed text, including a partial tag", () => {
    const id = "a5863db5-fad7-41b6-a059-ae4a81ccd9f1";
    expect(stripDocTags(`B30 [doc:${id}#p7] và [doc:${id}#p2, doc:${id}#p3].`)).toBe("B30 và.");
    expect(stripDocTags(`B30 [doc:${id.slice(0, 8)}`)).toBe("B30");
    expect(stripDocTags("B30 [do")).toBe("B30");
    expect(stripDocTags("Xem [1]")).toBe("Xem [1]");
  });
});
