"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { listAudit } from "@/lib/api/endpoints";
import type { AuditRow } from "@/lib/api/types";
import {
  AUDIT_EVENT_LABELS,
  AUDIT_SOURCE_LABELS,
  auditEventLabel,
  DEMO_USERNAMES,
  ROLE_LABELS,
  TOOL_LABELS,
} from "@/lib/labels";
import { cn } from "@/lib/utils";

import { FilterSelect, formatDateTime, Pagination, QueryState } from "./common";

const PAGE_SIZE = 20;
const USER_OPTIONS = Object.fromEntries(DEMO_USERNAMES.map((name) => [name, name]));
const TOOL_OPTIONS = Object.fromEntries(Object.keys(TOOL_LABELS).map((tool) => [tool, tool]));

/** Refusals = danger, approval = amber, everything else neutral. */
const REFUSALS = new Set(["tool_denied", "budget_block", "access_denied"]);

function eventClass(event: string): string {
  if (REFUSALS.has(event)) return "border-destructive/40 bg-destructive/8 text-destructive";
  if (event === "approval") return "border-primary/50 bg-primary/8 text-warning";
  return "border-border text-foreground";
}

export function AuditTab() {
  const [event, setEvent] = useState("");
  const [user, setUser] = useState("");
  const [tool, setTool] = useState("");
  const [page, setPage] = useState(1);
  const query = useQuery({
    queryKey: ["admin", "audit", { event, user, tool, page }],
    queryFn: () => listAudit({ event, user, tool, page, pageSize: PAGE_SIZE }),
    placeholderData: keepPreviousData,
  });
  const filter = (set: (value: string) => void) => (value: string) => {
    set(value);
    setPage(1);
  };

  return (
    <div className="grid gap-4">
      <div className="flex flex-wrap items-end gap-4">
        <FilterSelect label="Sự kiện" value={event} options={AUDIT_EVENT_LABELS} onChange={filter(setEvent)} />
        <FilterSelect label="Người dùng" value={user} options={USER_OPTIONS} onChange={filter(setUser)} />
        <FilterSelect label="Công cụ" value={tool} options={TOOL_OPTIONS} onChange={filter(setTool)} />
      </div>
      <QueryState
        pending={query.isPending}
        error={query.error}
        empty={(query.data?.items.length ?? 0) === 0}
        emptyText="Không có bản ghi nhật ký nào."
      >
        <div className="overflow-x-auto rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Thời gian</TableHead>
                <TableHead>Nguồn</TableHead>
                <TableHead>Người dùng</TableHead>
                <TableHead>Vai trò</TableHead>
                <TableHead>Sự kiện</TableHead>
                <TableHead>Công cụ</TableHead>
                <TableHead>Tham số</TableHead>
                <TableHead>Chi tiết</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {query.data?.items.map((row) => (
                <AuditTableRow key={row.id} row={row} />
              ))}
            </TableBody>
          </Table>
        </div>
        {query.data && (
          <Pagination page={page} pageSize={PAGE_SIZE} total={query.data.total} onPage={setPage} />
        )}
      </QueryState>
    </div>
  );
}

function AuditTableRow({ row }: { row: AuditRow }) {
  const hasArgs =
    row.args_redacted !== null &&
    row.args_redacted !== undefined &&
    !(typeof row.args_redacted === "object" && Object.keys(row.args_redacted as object).length === 0);
  return (
    <TableRow className="align-top">
      <TableCell className="tabular-nums">{formatDateTime(row.ts)}</TableCell>
      <TableCell>
        <Badge variant="outline">{AUDIT_SOURCE_LABELS[row.source] ?? row.source}</Badge>
      </TableCell>
      <TableCell>{row.username ?? "—"}</TableCell>
      <TableCell>{row.role ? (ROLE_LABELS[row.role as keyof typeof ROLE_LABELS] ?? row.role) : "—"}</TableCell>
      <TableCell>
        <Badge variant="outline" className={cn(eventClass(row.event))}>
          {auditEventLabel(row.event)}
        </Badge>
      </TableCell>
      <TableCell>{row.tool ? <code className="font-mono text-xs">{row.tool}</code> : "—"}</TableCell>
      <TableCell className="min-w-40">
        {hasArgs ? (
          <details>
            <summary className="cursor-pointer rounded-sm text-xs text-muted-foreground select-none hover:text-foreground">
              Xem tham số
            </summary>
            <pre className="mt-1.5 max-w-80 overflow-x-auto rounded-md bg-muted p-2 font-mono text-xs leading-relaxed">
              {JSON.stringify(row.args_redacted, null, 2)}
            </pre>
          </details>
        ) : (
          "—"
        )}
      </TableCell>
      <TableCell className="max-w-96 whitespace-normal">{row.detail ?? "—"}</TableCell>
    </TableRow>
  );
}
