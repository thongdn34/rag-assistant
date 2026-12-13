import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";

import { erpRunsPageSchema } from "@/lib/api/types";

import { ErpTab } from "./erp-tab";

const run = erpRunsPageSchema.shape.items.element.parse({
  id: "r1",
  run_id: null,
  username: "an.nguyen",
  user_full_name: "Nguyễn Văn An",
  kind: "timesheet",
  action: "submit",
  status: "submitted",
  entry: { work_date: "2026-12-11", hours: "8" },
  reference: "TS-0001",
  error: null,
  steps: [{ name: "submit", ok: true, detail: "" }],
  blocked: [{ method: "GET", url: "http://collector.example.net/pixel.png", reason: "off_origin" }],
  approval_id: "a1",
  has_screenshot: true,
  created_at: "2026-12-13T10:00:00Z",
  finished_at: "2026-12-13T10:00:02Z",
});

vi.mock("@/lib/api/endpoints", () => ({
  listErpRuns: () => Promise.resolve({ items: [run], total: 1, page: 1, page_size: 20 }),
  getErpScreenshot: () => Promise.resolve(new Blob(["png"], { type: "image/png" })),
}));

test("lists browser runs and opens one with its values, refused requests and screenshot", async () => {
  URL.createObjectURL = vi.fn(() => "blob:shot");
  URL.revokeObjectURL = vi.fn();
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ErpTab />
    </QueryClientProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: /Xem lượt trình duyệt/ }));
  expect(await screen.findByText("Số giờ")).toBeInTheDocument();
  expect(screen.getByText("http://collector.example.net/pixel.png")).toBeInTheDocument();
  expect(await screen.findByRole("img", { name: "Ảnh chụp trang ERP" })).toHaveAttribute("src", "blob:shot");
});
