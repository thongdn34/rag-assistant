import type { Citation } from "@/lib/api/types";

import type { EventData, RunEvent } from "./events";

export type RunPhase = "idle" | "running" | "awaiting_approval" | "completed" | "failed";

export type ToolStep = {
  step: number;
  tool: string;
  args: Record<string, unknown>;
  status: "running" | "ok" | "failed" | "denied";
  summary: string | null;
  /** Server-measured duration (`tool.result`/`tool.denied` `ms`); null until known or when absent. */
  ms: number | null;
  startedAt?: number;
  endedAt?: number;
};

export type ApprovalItem = {
  step: number;
  approvalId: string;
  tool: string;
  args: Record<string, unknown>;
  summary: string | null;
  status: "pending" | "approved" | "rejected";
  comment: string | null;
};

export type LearningItem = EventData<"learning.proposed">;

export type RunState = {
  /** Highest SSE `seq` applied; events at or below it are replays and ignored. */
  lastSeq: number;
  phase: RunPhase;
  context: EventData<"context.loaded"> | null;
  steps: ToolStep[];
  approvals: ApprovalItem[];
  /** Streamed text of the latest llm step (raw model text, may contain `[doc:…]` tags). */
  stream: { step: number; text: string } | null;
  final: { messageId: string; text: string; citations: Citation[] } | null;
  stats: EventData<"run.completed"> | null;
  error: string | null;
  learning: LearningItem[];
};

export const initialRunState: RunState = {
  lastSeq: 0,
  phase: "idle",
  context: null,
  steps: [],
  approvals: [],
  stream: null,
  final: null,
  stats: null,
  error: null,
  learning: [],
};

function upsertStep(steps: ToolStep[], step: number, update: (current: ToolStep | undefined) => ToolStep) {
  const index = steps.findIndex((s) => s.step === step);
  const next = update(index >= 0 ? steps[index] : undefined);
  if (index >= 0) return steps.map((s, i) => (i === index ? next : s));
  return [...steps, next].sort((a, b) => a.step - b.step);
}

function phaseAfterApprovals(approvals: ApprovalItem[], phase: RunPhase): RunPhase {
  if (phase === "completed" || phase === "failed") return phase;
  return approvals.some((a) => a.status === "pending") ? "awaiting_approval" : "running";
}

/** Pure reducer: run view model from SSE events (SPEC §7). Replayed events (`seq ≤ lastSeq`) are no-ops. */
export function runReducer(state: RunState, event: RunEvent): RunState {
  if (event.seq !== null) {
    if (event.seq <= state.lastSeq) return state;
    state = { ...state, lastSeq: event.seq };
  }
  const at = event.receivedAt;
  switch (event.type) {
    case "run.started":
      return state.phase === "idle" ? { ...state, phase: "running" } : state;
    case "context.loaded":
      return { ...state, context: event.data, phase: state.phase === "idle" ? "running" : state.phase };
    case "step.started":
      if (event.data.kind === "llm") return { ...state, stream: { step: event.data.step, text: "" } };
      return state;
    case "tool.call": {
      const { step, tool, args } = event.data;
      return {
        ...state,
        steps: upsertStep(state.steps, step, (current) => ({
          step,
          tool,
          args,
          status: current?.status ?? "running",
          summary: current?.summary ?? null,
          ms: current?.ms ?? null,
          startedAt: current?.startedAt ?? at,
          endedAt: current?.endedAt,
        })),
      };
    }
    case "tool.result": {
      const { step, tool, ok, summary, ms } = event.data;
      return {
        ...state,
        steps: upsertStep(state.steps, step, (current) => ({
          step,
          tool,
          args: current?.args ?? {},
          status: ok ? "ok" : "failed",
          summary,
          ms: ms ?? null,
          startedAt: current?.startedAt,
          endedAt: at,
        })),
      };
    }
    case "tool.denied": {
      const { step, tool, reason, ms } = event.data;
      return {
        ...state,
        steps: upsertStep(state.steps, step, (current) => ({
          step,
          tool,
          args: current?.args ?? {},
          status: "denied",
          summary: reason,
          ms: ms ?? null,
          startedAt: current?.startedAt,
          endedAt: at,
        })),
      };
    }
    case "approval.required": {
      const { step, approval_id, tool, args, summary } = event.data;
      if (state.approvals.some((a) => a.approvalId === approval_id)) return state;
      const approvals = [
        ...state.approvals,
        { step, approvalId: approval_id, tool, args, summary, status: "pending" as const, comment: null },
      ].sort((a, b) => a.step - b.step);
      return { ...state, approvals, phase: phaseAfterApprovals(approvals, state.phase) };
    }
    case "approval.resolved": {
      const { approval_id, approve, comment, step, tool } = event.data;
      const status = approve ? ("approved" as const) : ("rejected" as const);
      const exists = state.approvals.some((a) => a.approvalId === approval_id);
      const approvals = exists
        ? state.approvals.map((a) => (a.approvalId === approval_id ? { ...a, status, comment } : a))
        : [
            ...state.approvals,
            {
              step: step ?? 0,
              approvalId: approval_id,
              tool: tool ?? "",
              args: {},
              summary: null,
              status,
              comment,
            },
          ];
      return { ...state, approvals, phase: phaseAfterApprovals(approvals, state.phase) };
    }
    case "message.delta": {
      const { step, text } = event.data;
      const stream =
        state.stream && state.stream.step === step
          ? { step, text: state.stream.text + text }
          : state.stream && state.stream.step > step
            ? state.stream
            : { step, text };
      return { ...state, stream };
    }
    case "message.final": {
      const { message_id, text, citations } = event.data;
      return { ...state, final: { messageId: message_id, text, citations }, stream: null };
    }
    case "run.completed":
      return {
        ...state,
        phase: "completed",
        stats: event.data,
        stream: null,
        steps: state.steps.map((s) => (s.status === "running" ? { ...s, status: "failed" } : s)),
      };
    case "run.failed":
      return {
        ...state,
        phase: "failed",
        error: event.data.error,
        stream: null,
        steps: state.steps.map((s) => (s.status === "running" ? { ...s, status: "failed" } : s)),
      };
    case "learning.proposed":
      if (state.learning.some((l) => l.id === event.data.id)) return state;
      return { ...state, learning: [...state.learning, event.data] };
    default:
      return state;
  }
}

/** The tool currently running (status line under the streamed text), if any. */
export function activeTool(state: RunState): string | null {
  if (state.phase !== "running") return null;
  const running = [...state.steps].reverse().find((s) => s.status === "running");
  return running?.tool ?? null;
}

export const isActivePhase = (phase: RunPhase) => phase === "running" || phase === "awaiting_approval";
