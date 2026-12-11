"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { formatTokensCompact, formatUsdPrecise } from "@/lib/admin/cost-chart";
import { listAdminRuns } from "@/lib/api/endpoints";
import { formatDuration, formatNumber } from "@/lib/format";
import { DEMO_USERNAMES, RUN_STATUS_LABELS } from "@/lib/labels";

import { FilterSelect, formatDateTime, Pagination, QueryState, RunStatusBadge } from "./common";
import { RunSheet } from "./run-sheet";

const PAGE_SIZE = 20;
const USER_OPTIONS = Object.fromEntries(DEMO_USERNAMES.map((name) => [name, name]));

export function RunsTab() {
  const [user, setUser] = useState("");
  const [status, setStatus] = useState("");
  const [page, setPage] = useState(1);
  const [openRun, setOpenRun] = useState<string | null>(null);
  const query = useQuery({
    queryKey: ["admin", "runs", { user, status, page }],
    queryFn: () => listAdminRuns({ user, status, page, pageSize: PAGE_SIZE }),
    placeholderData: keepPreviousData,
  });

  return (
    <div className="grid gap-4">
      <div className="flex flex-wrap items-end gap-4">
        <FilterSelect
          label="Người dùng"
          value={user}
          options={USER_OPTIONS}
          onChange={(value) => {
            setUser(value);
            setPage(1);
          }}
        />
        <FilterSelect
          label="Trạng thái"
          value={status}
          options={RUN_STATUS_LABELS}
          onChange={(value) => {
            setStatus(value);
            setPage(1);
          }}
        />
      </div>
      <QueryState
        pending={query.isPending}
        error={query.error}
        empty={(query.data?.items.length ?? 0) === 0}
        emptyText="Chưa có lượt chạy nào."
      >
        <div className="overflow-x-auto rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Thời gian</TableHead>
                <TableHead>Người dùng</TableHead>
                <TableHead>Hội thoại</TableHead>
                <TableHead>Trạng thái</TableHead>
                <TableHead className="text-right">Bước</TableHead>
                <TableHead className="text-right">Tokens</TableHead>
                <TableHead className="text-right">Chi phí</TableHead>
                <TableHead className="text-right">Độ trễ</TableHead>
                <TableHead>Kỹ năng dùng</TableHead>
                <TableHead>Loại tác vụ</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {query.data?.items.map((run) => (
                <TableRow key={run.id} className="cursor-pointer" onClick={() => setOpenRun(run.id)}>
                  <TableCell className="tabular-nums">
                    <button
                      type="button"
                      className="rounded-sm text-left hover:underline"
                      aria-label={`Xem các bước của lượt chạy lúc ${formatDateTime(run.created_at)}`}
                      onClick={(event) => {
                        event.stopPropagation();
                        setOpenRun(run.id);
                      }}
                    >
                      {formatDateTime(run.created_at)}
                    </button>
                  </TableCell>
                  <TableCell>{run.username}</TableCell>
                  <TableCell className="max-w-64 truncate" title={run.conversation_title ?? undefined}>
                    {run.conversation_title ?? "—"}
                  </TableCell>
                  <TableCell>
                    <RunStatusBadge status={run.status} />
                  </TableCell>
                  <TableCell className="text-right tabular-nums">{formatNumber(run.steps)}</TableCell>
                  <TableCell className="text-right tabular-nums">
                    {formatTokensCompact(run.tokens_in + run.tokens_out)}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">{formatUsdPrecise(run.cost_usd)}</TableCell>
                  <TableCell className="text-right tabular-nums">
                    {run.latency_ms !== null ? formatDuration(run.latency_ms) : "—"}
                  </TableCell>
                  <TableCell>
                    {run.skills_used.length > 0 ? (
                      <span className="flex flex-wrap gap-1">
                        {run.skills_used.map((skill) => (
                          <Badge key={skill.id} variant="secondary">
                            {skill.name} v{skill.version}
                          </Badge>
                        ))}
                      </span>
                    ) : (
                      "—"
                    )}
                  </TableCell>
                  <TableCell>{run.task_type ?? "—"}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
        {query.data && (
          <Pagination page={page} pageSize={PAGE_SIZE} total={query.data.total} onPage={setPage} />
        )}
      </QueryState>
      <RunSheet runId={openRun} onOpenChange={(open) => !open && setOpenRun(null)} />
    </div>
  );
}
