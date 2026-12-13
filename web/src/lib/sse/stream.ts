import { createParser } from "eventsource-parser";

import { ApiError, apiUrl, authHeaders, CREDENTIALS, errorDetail, handleUnauthorized } from "@/lib/api/client";

import { parseRunEvent, TERMINAL_EVENTS, type RunEvent } from "./events";

export type StreamOptions = {
  runId: string;
  /** Resume after this SSE id (0 = full replay). */
  lastEventId?: number;
  onEvent: (event: RunEvent) => void;
  signal: AbortSignal;
  /** Stamp events with `Date.now()` (step durations); off for replays of finished runs. */
  timestamps?: boolean;
  /** Injectable for tests. */
  fetchImpl?: typeof fetch;
  sleep?: (ms: number, signal: AbortSignal) => Promise<void>;
};

const MAX_BACKOFF_MS = 15_000;

function defaultSleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const timer = setTimeout(resolve, ms);
    signal.addEventListener("abort", () => {
      clearTimeout(timer);
      resolve();
    });
  });
}

/**
 * Reads a run's SSE stream with `fetch` (the demo endpoint needs the Bearer header), reconnecting with
 * `Last-Event-ID` and exponential backoff until `run.completed` / `run.failed` or abort.
 * Throws `ApiError` for 4xx responses (401 also ends the session).
 */
export async function streamRunEvents(options: StreamOptions): Promise<void> {
  const { runId, onEvent, signal } = options;
  const doFetch = options.fetchImpl ?? fetch;
  const sleep = options.sleep ?? defaultSleep;
  let lastId = options.lastEventId ?? 0;
  let attempt = 0;
  let done = false;

  while (!done && !signal.aborted) {
    let received = false;
    try {
      const headers: Record<string, string> = { Accept: "text/event-stream", ...authHeaders() };
      if (lastId > 0) headers["Last-Event-ID"] = String(lastId);
      const response = await doFetch(apiUrl(`/chat/runs/${encodeURIComponent(runId)}/events`), {
        headers,
        signal,
        cache: "no-store",
        credentials: CREDENTIALS,
      });
      if (!response.ok) {
        if (response.status === 401) handleUnauthorized();
        if (response.status >= 400 && response.status < 500) {
          const payload: unknown = await response.json().catch(() => null);
          throw new ApiError(response.status, errorDetail(payload, response.status));
        }
        throw new Error(`SSE ${response.status}`);
      }
      if (!response.body) throw new Error("SSE without body");
      const parser = createParser({
        onEvent(message) {
          const event = parseRunEvent(message, options.timestamps ? Date.now() : undefined);
          if (event.seq !== null) {
            if (event.seq <= lastId) return;
            lastId = event.seq;
          }
          received = true;
          onEvent(event);
          if (message.event && TERMINAL_EVENTS.has(message.event)) done = true;
        },
      });
      const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
      try {
        while (!done) {
          const { value, done: ended } = await reader.read();
          if (ended) break;
          parser.feed(value);
        }
      } finally {
        if (done) await reader.cancel().catch(() => {});
        reader.releaseLock();
      }
    } catch (error) {
      if (signal.aborted) return;
      if (error instanceof ApiError) throw error;
    }
    if (done || signal.aborted) return;
    attempt = received ? 1 : attempt + 1;
    await sleep(Math.min(MAX_BACKOFF_MS, 500 * 2 ** attempt), signal);
  }
}
