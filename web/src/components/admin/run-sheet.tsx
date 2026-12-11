"use client";

import { useQuery } from "@tanstack/react-query";
import { Loader2Icon } from "lucide-react";
import { useMemo } from "react";

import { TracePanel } from "@/components/chat/trace-panel";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { getAdminRun } from "@/lib/api/endpoints";
import type { RunEventRecord } from "@/lib/api/types";
import { parseRunEvent } from "@/lib/sse/events";
import { initialRunState, runReducer, type RunPhase, type RunState } from "@/lib/sse/reducer";

import { formatDateTime, RunStatusBadge } from "./common";

/** Run view model from the stored events (the same reducer as the live SSE stream). */
export function runStateFromEvents(events: readonly RunEventRecord[]): RunState {
  return events
    .map((event) => parseRunEvent({ event: event.type, id: String(event.seq), data: JSON.stringify(event.data) }))
    .reduce(runReducer, initialRunState);
}

const PHASE_BY_STATUS: Record<string, RunPhase> = {
  running: "running",
  awaiting_approval: "awaiting_approval",
  completed: "completed",
  failed: "failed",
  denied: "failed",
};

type Props = { runId: string | null; onOpenChange: (open: boolean) => void };

/** Right sheet with a run's steps: the chat trace timeline in read-only mode, fed by the stored events. */
export function RunSheet({ runId, onOpenChange }: Props) {
  return (
    <Sheet open={runId !== null} onOpenChange={onOpenChange}>
      <SheetContent side="right" className="w-full gap-0 data-[side=right]:w-full data-[side=right]:sm:max-w-[480px]">
        {runId && <RunDetail key={runId} runId={runId} />}
      </SheetContent>
    </Sheet>
  );
}

function RunDetail({ runId }: { runId: string }) {
  const query = useQuery({ queryKey: ["admin", "run", runId], queryFn: () => getAdminRun(runId) });
  const run = query.data;
  const state = useMemo(() => (run ? runStateFromEvents(run.events) : undefined), [run]);
  return (
    <>
      <SheetHeader className="border-b pr-12">
        <SheetTitle className="leading-snug">{run?.conversation_title ?? "Lượt chạy"}</SheetTitle>
        <SheetDescription render={<div />} className="flex flex-wrap items-center gap-2">
          {run ? (
            <>
              <span>
                {run.user_full_name} ({run.username})
              </span>
              <span aria-hidden>·</span>
              <span className="tabular-nums">{formatDateTime(run.created_at)}</span>
              <RunStatusBadge status={run.status} />
              {run.task_type && <span>· {run.task_type}</span>}
            </>
          ) : (
            <span>Đang tải…</span>
          )}
        </SheetDescription>
      </SheetHeader>
      <div className="min-h-0 flex-1">
        {query.isPending ? (
          <p role="status" className="flex items-center gap-2 p-4 text-muted-foreground">
            <Loader2Icon className="size-4 animate-spin" aria-hidden /> Đang tải các bước…
          </p>
        ) : query.isError ? (
          <p className="p-4 text-destructive">{query.error.message}</p>
        ) : (
          <TracePanel
            runId={runId}
            run={state}
            phase={state && state.phase !== "idle" ? state.phase : (PHASE_BY_STATUS[run?.status ?? ""] ?? "idle")}
            readOnly
            hideHeader
          />
        )}
      </div>
    </>
  );
}
