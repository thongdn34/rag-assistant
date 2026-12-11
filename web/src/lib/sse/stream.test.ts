// @vitest-environment node
import { describe, expect, test, vi } from "vitest";

import { sessionStore } from "@/lib/auth/store";

import type { RunEvent } from "./events";
import { streamRunEvents } from "./stream";

function sse(chunks: string[], status = 200): Response {
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      const encoder = new TextEncoder();
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
  return new Response(body, { status, headers: { "Content-Type": "text/event-stream" } });
}

const block = (id: number, event: string, data: unknown) => `id: ${id}\nevent: ${event}\ndata: ${JSON.stringify(data)}\n\n`;

describe("streamRunEvents", () => {
  test("sends the bearer token, reconnects with Last-Event-ID and stops on run.completed", async () => {
    sessionStore.get = () => ({
      token: "tok",
      user: {
        id: "u",
        username: "an.nguyen",
        full_name: "Nguyễn Văn An",
        role: "engineer",
        department_code: "construction",
        project_codes: ["MHC-A"],
        acl_groups: ["all-staff"],
      },
    });
    const calls: Headers[] = [];
    const responses = [
      sse([block(1, "run.started", { run_id: "r" }), ": ping\n\n", block(2, "step.started", { step: 1, kind: "llm" }).slice(0, 10)]),
      sse([block(2, "step.started", { step: 1, kind: "llm" }), block(3, "run.completed", { steps: 0, tokens_in: 1, tokens_out: 2, cost_usd: 0, latency_ms: 5 }), block(4, "ignored", {})]),
    ];
    const fetchImpl = vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
      calls.push(new Headers(init?.headers));
      return responses.shift()!;
    });
    const events: RunEvent[] = [];
    await streamRunEvents({
      runId: "r",
      onEvent: (event) => events.push(event),
      signal: new AbortController().signal,
      fetchImpl: fetchImpl as unknown as typeof fetch,
      sleep: async () => {},
    });
    expect(events.map((e) => [e.seq, e.type])).toEqual([
      [1, "run.started"],
      [2, "step.started"],
      [3, "run.completed"],
    ]);
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    expect(calls[0].get("Authorization")).toBe("Bearer tok");
    expect(calls[0].get("Last-Event-ID")).toBeNull();
    expect(calls[1].get("Last-Event-ID")).toBe("1");
  });
});
