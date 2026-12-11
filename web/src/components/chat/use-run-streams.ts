"use client";

import { useCallback, useEffect, useReducer, useRef } from "react";

import { ApiError } from "@/lib/api/client";
import type { RunEvent } from "@/lib/sse/events";
import { initialRunState, runReducer, type RunState } from "@/lib/sse/reducer";
import { streamRunEvents } from "@/lib/sse/stream";

type RunsAction = { runId: string; event: RunEvent };

function runsReducer(state: Record<string, RunState>, action: RunsAction): Record<string, RunState> {
  const current = state[action.runId] ?? initialRunState;
  const next = runReducer(current, action.event);
  return next === current && action.runId in state ? state : { ...state, [action.runId]: next };
}

export type WatchOptions = {
  /** The run is (or may be) still active: stamp events for step durations, notify on events. */
  live: boolean;
};

type Callbacks = {
  onEvent?: (runId: string, event: RunEvent, live: boolean) => void;
  onEnded?: (runId: string) => void;
};

/** SSE run views keyed by run id; `watch` opens (once) a stream that replays then follows a run. */
export function useRunStreams(callbacks: Callbacks) {
  const [runs, dispatch] = useReducer(runsReducer, {});
  const controllers = useRef(new Map<string, AbortController>());
  const callbacksRef = useRef(callbacks);
  useEffect(() => {
    callbacksRef.current = callbacks;
  });

  const watch = useCallback((runId: string, { live }: WatchOptions) => {
    if (controllers.current.has(runId)) return;
    const controller = new AbortController();
    controllers.current.set(runId, controller);
    streamRunEvents({
      runId,
      signal: controller.signal,
      timestamps: live,
      onEvent: (event) => {
        dispatch({ runId, event });
        callbacksRef.current.onEvent?.(runId, event, live);
      },
    })
      .catch((error: unknown) => {
        const message = error instanceof ApiError ? error.message : "Không đọc được luồng sự kiện.";
        dispatch({ runId, event: { seq: null, type: "run.failed", data: { error: message } } });
      })
      .finally(() => {
        if (!controller.signal.aborted) callbacksRef.current.onEnded?.(runId);
      });
  }, []);

  useEffect(() => {
    const map = controllers.current;
    return () => {
      for (const controller of map.values()) controller.abort();
      map.clear();
    };
  }, []);

  return { runs, watch };
}
