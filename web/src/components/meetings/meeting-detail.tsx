"use client";

import { TriangleAlertIcon } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import type { ActionItem, MeetingDetail } from "@/lib/api/types";
import { formatClock, formatDay, RFI_STATUS_LABELS } from "@/lib/meetings/format";

/** Minutes and transcript of one meeting. Everything from the recording is rendered as plain text. */
export function MeetingMinutes({ meeting }: { meeting: MeetingDetail }) {
  const minutes = meeting.minutes;
  return (
    <article className="grid min-w-0 gap-5">
      <header className="grid gap-1">
        <h2 className="text-lg font-semibold">{meeting.title}</h2>
        <p className="flex flex-wrap items-center gap-2 text-muted-foreground">
          <span>
            {meeting.project_code} · ngày {formatDay(meeting.meeting_date)}
            {meeting.duration_s !== null && ` · dài ${formatClock(meeting.duration_s)}`}
          </span>
          {meeting.transcriber === "mock" && <Badge variant="outline">Chép lời mô phỏng</Badge>}
        </p>
      </header>

      {meeting.status === "failed" && <p className="text-destructive">{meeting.error}</p>}

      {minutes && (
        <>
          {minutes.warnings.length > 0 && (
            <div role="note" className="flex items-start gap-2 rounded-lg border border-primary/50 bg-primary/6 p-3">
              <TriangleAlertIcon className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
              <ul className="grid gap-1">
                {minutes.warnings.map((warning, index) => (
                  <li key={index}>{warning}</li>
                ))}
              </ul>
            </div>
          )}
          <p className="leading-relaxed">{minutes.summary}</p>

          <section className="grid gap-2">
            <h3 className="font-semibold">Quyết định</h3>
            {minutes.decisions.length === 0 ? (
              <p className="text-muted-foreground">Không có quyết định nào.</p>
            ) : (
              <ul className="list-disc space-y-1 pl-5">
                {minutes.decisions.map((decision, index) => (
                  <li key={index}>
                    {decision.text} <Time at={decision.at} />
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className="grid gap-2">
            <h3 className="font-semibold">Việc cần làm</h3>
            {minutes.action_items.length === 0 ? (
              <p className="text-muted-foreground">Không có việc nào được giao.</p>
            ) : (
              <div className="rounded-lg border">
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>Công việc</TableHead>
                      <TableHead>Người phụ trách</TableHead>
                      <TableHead>Hạn</TableHead>
                      <TableHead>RFI liên quan</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {minutes.action_items.map((item, index) => (
                      <ActionRow key={index} item={item} />
                    ))}
                  </TableBody>
                </Table>
              </div>
            )}
          </section>
        </>
      )}

      {meeting.transcript.length > 0 && (
        <details className="rounded-lg border p-3">
          <summary className="cursor-pointer font-semibold">Bản chép lời</summary>
          <ol className="mt-3 grid gap-2">
            {meeting.transcript.map((segment, index) => (
              <li key={index} className="flex gap-3">
                <span className="shrink-0 text-muted-foreground tabular-nums">{formatClock(segment.start)}</span>
                <span>{segment.text}</span>
              </li>
            ))}
          </ol>
        </details>
      )}
    </article>
  );
}

function Time({ at }: { at: number | null }) {
  if (at === null) return null;
  return <span className="text-xs text-muted-foreground tabular-nums">({formatClock(at)})</span>;
}

function ActionRow({ item }: { item: ActionItem }) {
  return (
    <TableRow className="align-top">
      <TableCell className="min-w-56 whitespace-normal">
        {item.task} <Time at={item.at} />
        {item.notes.map((note) => (
          <p key={note} className="text-xs text-muted-foreground">
            {note}
          </p>
        ))}
      </TableCell>
      <TableCell className="whitespace-normal">
        {item.employee ? (
          <>
            <p className="font-medium">{item.employee.full_name}</p>
            <p className="text-xs text-muted-foreground">
              {item.employee.title} · {item.employee.code}
            </p>
          </>
        ) : (
          item.owner || <span className="text-muted-foreground">Chưa nêu</span>
        )}
      </TableCell>
      <TableCell className="tabular-nums">{item.due_date ? formatDay(item.due_date) : item.due_text || "—"}</TableCell>
      <TableCell className="min-w-44 whitespace-normal">
        {item.rfis.length === 0
          ? "—"
          : item.rfis.map((rfi) => (
              <p key={rfi.number} title={rfi.title}>
                RFI số {rfi.number} · {RFI_STATUS_LABELS[rfi.status] ?? rfi.status}
                {rfi.match === "title" && <span className="text-xs text-muted-foreground"> (gợi ý theo tiêu đề)</span>}
              </p>
            ))}
      </TableCell>
    </TableRow>
  );
}
