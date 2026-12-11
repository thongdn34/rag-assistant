"use client";

import { LightbulbIcon } from "lucide-react";
import type { ReactNode } from "react";

import { Badge } from "@/components/ui/badge";
import { formatDuration, formatNumber, formatSeconds, formatUsd } from "@/lib/format";
import { toolLabel } from "@/lib/labels";
import type { ApprovalItem, LearningItem, RunPhase, RunState, ToolStep } from "@/lib/sse/reducer";
import { cn } from "@/lib/utils";

import { ApprovalCard, ApprovalOutcome } from "./approval-card";

const PHASE_LABELS: Partial<Record<RunPhase, { label: string; className: string }>> = {
  running: { label: "Đang chạy", className: "border-info/40 text-info" },
  awaiting_approval: { label: "Chờ duyệt", className: "border-primary/50 text-primary" },
  completed: { label: "Hoàn thành", className: "border-success/40 text-success" },
  failed: { label: "Lỗi", className: "border-destructive/40 text-destructive" },
};

type Dot = "info" | "success" | "danger" | "amber" | "muted";

const DOT_CLASS: Record<Dot, string> = {
  info: "bg-info",
  success: "bg-success",
  danger: "bg-destructive",
  amber: "bg-primary",
  muted: "bg-muted-foreground",
};

type Entry =
  | { kind: "tool"; order: number; step: ToolStep }
  | { kind: "approval"; order: number; approval: ApprovalItem }
  | { kind: "learning"; order: number; item: LearningItem };

function entries(run: RunState): Entry[] {
  const list: Entry[] = [
    ...run.steps.map((step) => ({ kind: "tool" as const, order: step.step, step })),
    ...run.approvals.map((approval) => ({ kind: "approval" as const, order: approval.step, approval })),
  ].sort((a, b) => a.order - b.order);
  return [...list, ...run.learning.map((item) => ({ kind: "learning" as const, order: Infinity, item }))];
}

type Props = {
  runId: string | null;
  run: RunState | undefined;
  /** Phase fallback from the stored run status while the replay loads. */
  phase: RunPhase;
  /** Read-only replay (admin run sheet): approvals show their outcome, never decision buttons. */
  readOnly?: boolean;
  /** Hide the panel's own title bar (when the host already has one). */
  hideHeader?: boolean;
};

/** Agent trace of one run: context, tool steps, approvals, learning, totals (SPEC §9). */
export function TracePanel({ runId, run, phase, readOnly = false, hideHeader = false }: Props) {
  const status = PHASE_LABELS[phase];
  return (
    <div className="flex h-full min-h-0 flex-col">
      {!hideHeader && (
        <div className="flex h-12 shrink-0 items-center justify-between gap-2 border-b px-4">
          <h2 className="font-semibold">Agent trace</h2>
          {runId && status && (
            <Badge variant="outline" className={status.className}>
              {status.label}
            </Badge>
          )}
        </div>
      )}
      <div className="min-h-0 flex-1 overflow-y-auto p-4">
        {!runId ? (
          <p className="text-muted-foreground">Chưa có lượt chạy nào.</p>
        ) : !run || run.lastSeq === 0 ? (
          <p className="text-muted-foreground" role="status">
            Đang tải…
          </p>
        ) : (
          <ol className="relative flex flex-col gap-4 before:absolute before:top-1 before:bottom-1 before:left-[3px] before:w-0.5 before:bg-border">
            {run.context && (
              <TimelineItem dot="info">
                <p>
                  {typeof run.context.history_messages === "number"
                    ? `Ngữ cảnh: ${formatNumber(run.context.history_messages)} tin nhắn trước`
                    : "Đã tải ngữ cảnh"}
                </p>
                {run.context.skills.length > 0 && (
                  <p className="mt-1.5 flex flex-wrap items-center gap-1.5">
                    <span className="text-muted-foreground">Kỹ năng:</span>
                    {run.context.skills.map((skill) => (
                      <Badge key={skill.id} variant="secondary">
                        {skill.name}
                      </Badge>
                    ))}
                  </p>
                )}
                {run.context.experiences.length > 0 && (
                  <p className="mt-1.5 text-muted-foreground">
                    Kinh nghiệm: {formatNumber(run.context.experiences.length)}
                  </p>
                )}
              </TimelineItem>
            )}
            {entries(run).map((entry) =>
              entry.kind === "tool" ? (
                <ToolItem key={`t${entry.step.step}`} step={entry.step} />
              ) : entry.kind === "approval" ? (
                <TimelineItem
                  key={`a${entry.approval.approvalId}`}
                  dot={
                    entry.approval.status === "pending"
                      ? "amber"
                      : entry.approval.status === "approved"
                        ? "success"
                        : "danger"
                  }
                >
                  {readOnly ? (
                    <ApprovalOutcome approval={entry.approval} />
                  ) : (
                    <ApprovalCard runId={runId} approval={entry.approval} compact />
                  )}
                </TimelineItem>
              ) : (
                <TimelineItem key={`l${entry.item.id}`} dot="info">
                  <p className="flex items-start gap-1.5">
                    <LightbulbIcon className="mt-0.5 size-4 shrink-0 text-primary" aria-hidden />
                    <span>
                      {entry.item.kind === "experience" ? "Đề xuất kinh nghiệm mới" : "Đề xuất kỹ năng mới"}:{" "}
                      <span className="font-medium">{entry.item.name}</span>
                      {entry.item.version ? ` (v${entry.item.version})` : ""} — chờ quản trị viên duyệt
                    </span>
                  </p>
                </TimelineItem>
              ),
            )}
            {run.phase === "failed" && run.error && (
              <TimelineItem dot="danger">
                <p className="text-destructive">{run.error}</p>
              </TimelineItem>
            )}
          </ol>
        )}
      </div>
      {run?.stats && (
        <p className="shrink-0 border-t px-4 py-3 text-xs text-muted-foreground tabular-nums">
          {formatNumber(run.stats.steps)} bước · {formatNumber(run.stats.tokens_in + run.stats.tokens_out)} tokens ·{" "}
          {formatUsd(run.stats.cost_usd)} · {formatSeconds(run.stats.latency_ms)}
        </p>
      )}
    </div>
  );
}

function TimelineItem({ dot, children }: { dot: Dot; children: ReactNode }) {
  return (
    <li className="relative pl-5">
      <span
        aria-hidden
        className={cn("absolute top-1.5 left-0 size-2 rounded-full ring-2 ring-background", DOT_CLASS[dot])}
      />
      {children}
    </li>
  );
}

const STEP_DOT: Record<ToolStep["status"], Dot> = {
  running: "info",
  ok: "success",
  failed: "danger",
  denied: "danger",
};

function ToolItem({ step }: { step: ToolStep }) {
  // The server-measured `ms` of tool.result/tool.denied; hidden only when the event carried none.
  const duration = step.ms;
  return (
    <TimelineItem dot={STEP_DOT[step.status]}>
      <div className="flex items-baseline justify-between gap-2">
        <code className="font-mono text-xs font-medium" title={toolLabel(step.tool)}>
          {step.tool}
        </code>
        <span className="shrink-0 text-xs text-muted-foreground tabular-nums">
          {step.status === "running"
            ? "Đang chạy…"
            : [step.status === "denied" ? "Bị từ chối" : null, duration !== null ? formatDuration(duration) : null]
                .filter(Boolean)
                .join(" · ")}
        </span>
      </div>
      {step.summary && (
        <p className={cn("mt-1 leading-snug", step.status === "denied" && "text-destructive")}>{step.summary}</p>
      )}
      {Object.keys(step.args).length > 0 && (
        <details className="mt-1.5 group">
          <summary className="cursor-pointer rounded-sm text-xs text-muted-foreground select-none hover:text-foreground">
            Tham số
          </summary>
          <pre className="mt-1.5 overflow-x-auto rounded-md bg-muted p-2 font-mono text-xs leading-relaxed">
            {JSON.stringify(step.args, null, 2)}
          </pre>
        </details>
      )}
    </TimelineItem>
  );
}
