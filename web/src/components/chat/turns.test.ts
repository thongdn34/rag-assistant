import { describe, expect, test } from "vitest";

import type { Message } from "@/lib/api/types";

import { buildTurns, turnPhase } from "./turns";

const msg = (id: string, role: "user" | "assistant", run: string, status: string): Message => ({
  id,
  role,
  content: `${role}-${id}`,
  citations: [],
  run_id: run,
  run_status: status,
  feedback: null,
  created_at: "2026-12-11T00:00:00Z",
});

describe("buildTurns", () => {
  test("pairs messages by run and appends unfetched local turns", () => {
    const turns = buildTurns(
      [msg("1", "user", "r1", "completed"), msg("2", "assistant", "r1", "completed"), msg("3", "user", "r2", "awaiting_approval")],
      [
        { conversationId: "c", runId: "r2", content: "dup" },
        { conversationId: "c", runId: "r3", content: "new" },
      ],
    );
    expect(turns.map((t) => [t.runId, t.userText, t.assistant?.id ?? null, t.runStatus])).toEqual([
      ["r1", "user-1", "2", "completed"],
      ["r2", "user-3", null, "awaiting_approval"],
      ["r3", "new", null, "running"],
    ]);
  });

  test("turnPhase prefers the live phase", () => {
    expect(turnPhase("idle", "awaiting_approval")).toBe("awaiting_approval");
    expect(turnPhase("completed", "running")).toBe("completed");
    expect(turnPhase(undefined, "denied")).toBe("failed");
  });
});
