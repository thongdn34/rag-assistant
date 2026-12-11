"use client";

import { CheckIcon, Loader2Icon, XIcon } from "lucide-react";
import { useId, useState } from "react";

import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { humanizeArgs, toolLabel } from "@/lib/labels";
import type { ApprovalItem } from "@/lib/sse/reducer";
import { cn } from "@/lib/utils";

import { useChatActions } from "./chat-context";

type Props = {
  runId: string;
  approval: ApprovalItem;
  /** Compact layout for the trace timeline: title, summary and actions only (no args list). */
  compact?: boolean;
};

/** Human approval for a write tool (`approval.required`), resolved by POST …/approval or `approval.resolved`. */
export function ApprovalCard({ runId, approval, compact = false }: Props) {
  const { decide, decisions } = useChatActions();
  const noteId = useId();
  const [noteOpen, setNoteOpen] = useState(false);
  const [note, setNote] = useState("");
  const local = decisions[approval.approvalId];
  const status =
    approval.status !== "pending"
      ? approval.status
      : local && !local.pending
        ? local.approve
          ? "approved"
          : "rejected"
        : "pending";
  const busy = local?.pending ?? false;
  const args = compact ? [] : humanizeArgs(approval.args);

  return (
    <section
      aria-label={`Cần duyệt: ${toolLabel(approval.tool)}`}
      className={cn(
        "rounded-lg border",
        status === "pending" ? "border-primary bg-primary/6" : "border-border bg-muted/50",
        compact ? "p-3" : "p-4",
      )}
    >
      <h3 className="font-semibold">Cần duyệt: {toolLabel(approval.tool)}</h3>
      {approval.summary && (
        <p className={cn("mt-1 leading-[1.6]", compact && "truncate")} title={compact ? approval.summary : undefined}>
          {approval.summary}
        </p>
      )}
      {args.length > 0 && (
        <dl className="mt-3 grid grid-cols-[minmax(0,max-content)_1fr] gap-x-4 gap-y-1">
          {args.map((arg) => (
            <div key={arg.key} className="contents">
              <dt className="text-muted-foreground">{arg.label}</dt>
              <dd className="min-w-0 break-words whitespace-pre-wrap">{arg.value}</dd>
            </div>
          ))}
        </dl>
      )}
      {status === "pending" ? (
        <div className={cn("flex flex-col gap-3", compact ? "mt-3" : "mt-4")}>
          {noteOpen && (
            <div className="grid gap-1.5">
              <label htmlFor={noteId} className="text-muted-foreground">
                Ghi chú
              </label>
              <Textarea
                id={noteId}
                value={note}
                maxLength={1000}
                rows={2}
                onChange={(event) => setNote(event.target.value)}
              />
            </div>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <Button
              disabled={busy}
              onClick={() => decide(runId, approval.approvalId, true, note.trim() || undefined)}
            >
              {busy ? <Loader2Icon className="animate-spin" /> : <CheckIcon />}
              Duyệt
            </Button>
            <Button
              variant="outline"
              disabled={busy}
              onClick={() => decide(runId, approval.approvalId, false, note.trim() || undefined)}
            >
              <XIcon />
              Từ chối
            </Button>
            {!noteOpen && !compact && (
              <Button
                variant="link"
                className="px-1"
                aria-expanded={false}
                onClick={() => setNoteOpen(true)}
              >
                Thêm ghi chú
              </Button>
            )}
          </div>
        </div>
      ) : (
        <OutcomeLine approved={status === "approved"} comment={approval.comment} />
      )}
    </section>
  );
}

function OutcomeLine({ approved, comment }: { approved: boolean; comment: string | null }) {
  return (
    <p
      className={cn(
        "mt-3 flex items-center gap-1.5 font-medium",
        approved ? "text-success" : "text-muted-foreground",
      )}
    >
      {approved ? <CheckIcon className="size-4" /> : <XIcon className="size-4" />}
      {approved ? "Đã duyệt" : "Đã từ chối"}
      {comment && <span className="font-normal text-muted-foreground">— {comment}</span>}
    </p>
  );
}

/** Read-only approval entry (admin run replay): title, one-line summary and the recorded outcome. */
export function ApprovalOutcome({ approval }: { approval: ApprovalItem }) {
  return (
    <section
      aria-label={`Phê duyệt: ${toolLabel(approval.tool)}`}
      className="rounded-lg border border-border bg-muted/50 p-3"
    >
      <h3 className="font-semibold">Cần duyệt: {toolLabel(approval.tool)}</h3>
      {approval.summary && (
        <p className="mt-1 truncate leading-[1.6]" title={approval.summary}>
          {approval.summary}
        </p>
      )}
      {approval.status === "pending" ? (
        <p className="mt-3 font-medium text-primary">Đang chờ người dùng duyệt</p>
      ) : (
        <OutcomeLine approved={approval.status === "approved"} comment={approval.comment} />
      )}
    </section>
  );
}
