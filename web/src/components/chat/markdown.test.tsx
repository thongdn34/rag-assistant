import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, test, vi } from "vitest";

import { AssistantMarkdown } from "./markdown";

const citations = [
  { n: 1, document_id: "d1", title: "Chỉ dẫn kỹ thuật", page: 7, snippet: "B30" },
  { n: 2, document_id: "d1", title: "Chỉ dẫn kỹ thuật", page: 2, snippet: "TCVN" },
];

describe("AssistantMarkdown", () => {
  test("renders [n] markers as superscript citation buttons", () => {
    const onCitation = vi.fn();
    render(
      <AssistantMarkdown
        text={"**Bê tông** B30 [1][2]. Không có nguồn [3]."}
        citations={citations}
        onCitation={onCitation}
      />,
    );
    const first = screen.getByRole("button", { name: "Trích dẫn 1: Chỉ dẫn kỹ thuật, trang 7" });
    expect(first.closest("sup")).not.toBeNull();
    expect(screen.getByRole("button", { name: /Trích dẫn 2/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Trích dẫn 3/ })).toBeNull();
    expect(screen.getByText(/Không có nguồn \[3\]/)).toBeInTheDocument();
    fireEvent.click(first);
    expect(onCitation).toHaveBeenCalledWith(citations[0]);
  });

  test("does not render raw HTML", () => {
    const { container } = render(<AssistantMarkdown text={'Xin chào <img src=x onerror="alert(1)"> <b>đậm</b>'} />);
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("b")).toBeNull();
  });

  test("shows link targets without making them clickable", () => {
    const { container } = render(<AssistantMarkdown text={"Xem [tại đây](https://evil.example/?d=1)."} />);
    expect(container.querySelector("a")).toBeNull();
    expect(container.textContent).toContain("tại đây (https://evil.example/?d=1)");
  });

  test("renders GFM tables", () => {
    const { container } = render(<AssistantMarkdown text={"| A | B |\n|---|---|\n| 1 | 2 |"} />);
    expect(container.querySelector("table")).not.toBeNull();
  });
});
