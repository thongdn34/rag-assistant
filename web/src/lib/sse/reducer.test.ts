import { describe, expect, test } from "vitest";

import { parseRunEvent, type RunEvent } from "./events";
import { activeTool, initialRunState, runReducer, type RunState } from "./reducer";

let seq = 0;
function ev(type: string, data: unknown, id: number | null = ++seq): RunEvent {
  return parseRunEvent({ event: type, id: id === null ? undefined : String(id), data: JSON.stringify(data) });
}
const reduce = (events: RunEvent[], state: RunState = initialRunState) => events.reduce(runReducer, state);

const DOC = "a5863db5-fad7-41b6-a059-ae4a81ccd9f1";

function scenario1(): RunEvent[] {
  seq = 0;
  return [
    ev("run.started", { run_id: "r1" }),
    ev("context.loaded", { history_messages: 2, skills: [], experiences: [] }),
    ev("step.started", { kind: "llm", step: 1 }),
    ev("step.started", { kind: "tool", step: 2 }),
    ev("tool.call", { args: { query: "tiêu chuẩn nghiệm thu bê tông móng", project_code: "MHC-A" }, step: 2, tool: "docs.search" }),
    ev("tool.result", { ok: true, step: 2, tool: "docs.search", summary: "6 đoạn tài liệu", ms: 412 }),
    ev("step.started", { kind: "llm", step: 3 }),
    ev("step.started", { kind: "tool", step: 4 }),
    ev("tool.call", { args: { status: "open", project_code: "MHC-A" }, step: 4, tool: "project.list_rfis" }),
    ev("tool.result", { ok: true, step: 4, tool: "project.list_rfis", summary: "4 RFI" }),
    ev("step.started", { kind: "llm", step: 5 }),
    ev("message.delta", { step: 5, text: "Theo tài liệu nội bộ: " }),
    ev("message.delta", { step: 5, text: `bê tông B30 [doc:${DOC}#p7]` }),
    ev("step.started", { kind: "verify", step: 6 }),
    ev("message.final", {
      message_id: "m1",
      text: "Theo tài liệu nội bộ: bê tông B30 [1]",
      citations: [{ n: 1, document_id: DOC, title: "Chỉ dẫn kỹ thuật", page: 7, snippet: "…B30…" }],
    }),
    ev("run.completed", { steps: 2, cost_usd: 0.0123, tokens_in: 7942, latency_ms: 526, tokens_out: 323 }),
  ];
}

describe("runReducer", () => {
  test("builds the scenario-1 run view", () => {
    const state = reduce(scenario1());
    expect(state.phase).toBe("completed");
    expect(state.lastSeq).toBe(16);
    expect(state.context).toEqual({ history_messages: 2, skills: [], experiences: [] });
    expect(state.steps.map((s) => [s.step, s.tool, s.status, s.summary, s.ms])).toEqual([
      [2, "docs.search", "ok", "6 đoạn tài liệu", 412],
      [4, "project.list_rfis", "ok", "4 RFI", null],
    ]);
    expect(state.steps[0].args).toEqual({ query: "tiêu chuẩn nghiệm thu bê tông móng", project_code: "MHC-A" });
    expect(state.stream).toBeNull();
    expect(state.final?.text).toBe("Theo tài liệu nội bộ: bê tông B30 [1]");
    expect(state.final?.citations[0]).toMatchObject({ n: 1, page: 7, document_id: DOC });
    expect(state.stats).toEqual({ steps: 2, cost_usd: 0.0123, tokens_in: 7942, latency_ms: 526, tokens_out: 323 });
    expect(state.approvals).toEqual([]);
  });

  test("streams the latest llm step and tracks the running tool", () => {
    const events = scenario1();
    let state = reduce(events.slice(0, 5)); // through tool.call docs.search
    expect(state.phase).toBe("running");
    expect(activeTool(state)).toBe("docs.search");
    state = reduce(events.slice(5, 13), state); // through both deltas of step 5
    expect(activeTool(state)).toBeNull();
    expect(state.stream).toEqual({ step: 5, text: `Theo tài liệu nội bộ: bê tông B30 [doc:${DOC}#p7]` });
    // A new llm step replaces the streamed text.
    state = runReducer(state, ev("step.started", { kind: "llm", step: 7 }, 100));
    expect(state.stream).toEqual({ step: 7, text: "" });
  });

  test("approval required → resolved", () => {
    seq = 0;
    const required = [
      ev("run.started", { run_id: "r3" }),
      ev("step.started", { kind: "approval", step: 10 }),
      ev("approval.required", {
        step: 10,
        approval_id: "ap-1",
        tool: "project.create_rfi",
        args: { project_code: "MHC-A", title: "Sai lệch cao độ" },
        summary: "Tạo RFI cho dự án MHC-A",
      }),
    ];
    let state = reduce(required);
    expect(state.phase).toBe("awaiting_approval");
    expect(state.approvals).toEqual([
      {
        step: 10,
        approvalId: "ap-1",
        tool: "project.create_rfi",
        args: { project_code: "MHC-A", title: "Sai lệch cao độ" },
        summary: "Tạo RFI cho dự án MHC-A",
        status: "pending",
        comment: null,
      },
    ]);
    expect(activeTool(state)).toBeNull();

    state = reduce(
      [
        ev("approval.resolved", { step: 10, approval_id: "ap-1", tool: "project.create_rfi", approve: true, comment: "OK" }),
        ev("step.started", { kind: "tool", step: 11 }),
        ev("tool.call", { step: 11, tool: "project.create_rfi", args: { project_code: "MHC-A" } }),
        ev("tool.result", { step: 11, tool: "project.create_rfi", ok: true, summary: "RFI số 6" }),
      ],
      state,
    );
    expect(state.phase).toBe("running");
    expect(state.approvals[0]).toMatchObject({ status: "approved", comment: "OK" });
    expect(state.steps.at(-1)).toMatchObject({ step: 11, status: "ok", summary: "RFI số 6" });
  });

  test("rejected approval", () => {
    seq = 0;
    const state = reduce([
      ev("approval.required", { step: 3, approval_id: "ap-2", tool: "hr.submit_leave_request", args: {}, summary: null }),
      ev("approval.resolved", { step: 3, approval_id: "ap-2", tool: "hr.submit_leave_request", approve: false, comment: null }),
    ]);
    expect(state.approvals[0].status).toBe("rejected");
    expect(state.phase).toBe("running");
  });

  test("denied step", () => {
    seq = 0;
    const state = reduce([
      ev("run.started", { run_id: "r4" }),
      ev("step.started", { kind: "tool", step: 2 }),
      ev("tool.call", { args: { employee_query: "Trần Thị Lan" }, step: 2, tool: "hr.get_salary" }),
      ev("tool.denied", { step: 2, tool: "hr.get_salary", reason: "Vai trò Kỹ sư không được phép.", ms: 3 }),
    ]);
    expect(state.steps).toEqual([
      expect.objectContaining({
        step: 2,
        tool: "hr.get_salary",
        status: "denied",
        summary: "Vai trò Kỹ sư không được phép.",
        ms: 3,
        args: { employee_query: "Trần Thị Lan" },
      }),
    ]);
  });

  test("learning.proposed is recorded once", () => {
    seq = 0;
    const proposed = { kind: "skill", id: "s1", name: "Lập RFI", version: 1 };
    const state = reduce([ev("learning.proposed", proposed), ev("learning.proposed", proposed, 50)]);
    expect(state.learning).toEqual([proposed]);
  });

  test("reconnect replay does not duplicate steps or text", () => {
    const events = scenario1();
    const partial = reduce(events.slice(0, 12)); // first delta applied
    // Reconnect with Last-Event-ID 8: the server (or a proxy) replays 9..16 — overlapping 9..12.
    const replayed = reduce(events.slice(8), partial);
    const once = reduce(events);
    expect(replayed).toEqual(once);
    expect(replayed.steps).toHaveLength(2);
  });

  test("tolerates unknown types and invalid payloads", () => {
    seq = 0;
    const state = reduce([
      ev("something.new", { foo: 1 }),
      ev("tool.call", { step: "x" }),
      ev("run.started", { run_id: "r" }),
    ]);
    expect(state.lastSeq).toBe(3);
    expect(state.steps).toEqual([]);
    expect(state.phase).toBe("running");
  });

  test("run.failed ends the run and fails running steps", () => {
    seq = 0;
    const state = reduce([
      ev("tool.call", { step: 2, tool: "docs.search", args: {} }),
      ev("run.failed", { error: "Vượt ngân sách" }),
    ]);
    expect(state.phase).toBe("failed");
    expect(state.error).toBe("Vượt ngân sách");
    expect(state.steps[0].status).toBe("failed");
  });
});
