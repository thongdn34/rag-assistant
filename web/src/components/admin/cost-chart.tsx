"use client";

import { OctagonAlertIcon, TableIcon, TriangleAlertIcon } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import {
  axisMax,
  barValueLabel,
  BUDGET_STATUS_LABELS,
  budgetStatus,
  formatPct,
  formatTokensCompact,
  formatUsdVi,
  gridTicks,
  monthLabel,
  scalePct,
  type BudgetStatus,
} from "@/lib/admin/cost-chart";
import type { Costs, CostRow } from "@/lib/api/types";
import { formatNumber } from "@/lib/format";
import { departmentLabel } from "@/lib/labels";
import { cn } from "@/lib/utils";

/** Department label: the API label, else our Vietnamese department name. */
const rowLabel = (row: CostRow) => row.label || departmentLabel(row.key);

/** Horizontal bars: monthly token budget used per department, with a dashed 100 % budget marker. */
export function CostChart({ costs }: { costs: Costs }) {
  const [asTable, setAsTable] = useState(false);
  const rows = costs.rows;
  const max = axisMax(rows.map((row) => row.budget_used_pct));
  const ticks = gridTicks(max);
  const budgetX = scalePct(100, max);
  const titleId = "cost-chart-title";

  return (
    <figure aria-labelledby={titleId} className="grid gap-4 rounded-lg border p-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <figcaption id={titleId} className="font-semibold">
          Mức dùng token theo phòng ban — tháng {monthLabel(costs.month)}
        </figcaption>
        <Button variant="outline" size="sm" aria-pressed={asTable} onClick={() => setAsTable((v) => !v)}>
          <TableIcon />
          {asTable ? "Xem biểu đồ" : "Xem bảng"}
        </Button>
      </div>

      {asTable ? (
        <CostTable rows={rows} />
      ) : (
        <div className="grid grid-cols-[minmax(7rem,9rem)_minmax(0,1fr)] gap-x-3 sm:grid-cols-[minmax(7rem,10rem)_minmax(0,1fr)_minmax(16rem,18rem)]">
          {/* plot area spans the bars column; value labels may extend into the reserve column */}
          <div className="col-start-2 row-start-1 h-5" aria-hidden>
            <div className="relative h-full">
              <span
                className="absolute bottom-0 -translate-x-1/2 text-xs whitespace-nowrap text-muted-foreground"
                style={{ left: `${budgetX}%` }}
              >
                Ngân sách
              </span>
            </div>
          </div>
          <ul className="col-[1/-1] row-start-2 grid grid-cols-subgrid" aria-label="Phòng ban">
            {rows.map((row) => (
              <BarRow key={row.key} row={row} max={max} />
            ))}
          </ul>
          <div className="relative col-start-2 row-start-2 pointer-events-none" aria-hidden>
            {ticks.map((tick) => (
              <span
                key={tick}
                className={cn(
                  "absolute inset-y-0",
                  tick === 100 ? "w-0 border-l border-dashed border-foreground/60" : "w-px bg-border",
                )}
                style={{ left: `${scalePct(tick, max)}%` }}
              />
            ))}
          </div>
          <div className="relative col-start-2 row-start-3 h-5" aria-hidden>
            {[0, ...ticks].map((tick) => (
              <span
                key={tick}
                className="absolute top-1 -translate-x-1/2 text-xs text-muted-foreground tabular-nums"
                style={{ left: `${scalePct(tick, max)}%` }}
              >
                {tick}%
              </span>
            ))}
          </div>
        </div>
      )}
      <p className="text-xs text-muted-foreground">
        Tổng tháng: {formatTokensCompact(costs.total_tokens)} tokens · {formatUsdVi(costs.total_cost_usd)} ·{" "}
        {formatNumber(costs.total_runs)} lượt chạy. Ngưỡng cảnh báo 80% ngân sách token.
      </p>
    </figure>
  );
}

function BarRow({ row, max }: { row: CostRow; max: number }) {
  const pct = row.budget_used_pct ?? 0;
  const width = scalePct(pct, max);
  const status = budgetStatus(row.budget_used_pct);
  const label = rowLabel(row);
  const summary = `${label}: ${formatPct(pct)} ngân sách, ${barValueLabel(row)}${
    status !== "ok" ? `, ${BUDGET_STATUS_LABELS[status]}` : ""
  }`;
  return (
    <li className="col-[1/-1] grid grid-cols-subgrid items-center">
      <span className="truncate py-3 pr-1 text-sm" title={label}>
        {label}
      </span>
      <Tooltip>
        <TooltipTrigger
          render={
            <button
              type="button"
              aria-label={summary}
              className="group relative z-10 h-10 w-full rounded-sm text-left outline-none focus-visible:ring-2 focus-visible:ring-ring"
            />
          }
        >
          <span
            aria-hidden
            className="absolute top-1/2 left-0 h-3.5 -translate-y-1/2 rounded-r-[4px] bg-chart-bar transition-opacity group-hover:opacity-80"
            style={{ width: `${width}%` }}
          />
          <span
            aria-hidden
            className="absolute top-1/2 flex -translate-y-1/2 items-center gap-2 pl-2 text-xs whitespace-nowrap tabular-nums"
            style={{ left: `${width}%` }}
          >
            <span>{barValueLabel(row)}</span>
            <StatusMark status={status} />
          </span>
        </TooltipTrigger>
        <TooltipContent side="top" align="start" className="block">
          <p className="font-medium">{label}</p>
          <dl className="mt-1 grid grid-cols-[auto_auto] gap-x-3 gap-y-0.5 tabular-nums">
            <dt>Tokens đã dùng</dt>
            <dd className="text-right">{formatNumber(row.tokens)}</dd>
            <dt>Ngân sách</dt>
            <dd className="text-right">{row.budget_tokens ? formatNumber(row.budget_tokens) : "—"}</dd>
            <dt>Đã dùng</dt>
            <dd className="text-right">{formatPct(pct)}</dd>
            <dt>Chi phí</dt>
            <dd className="text-right">{formatUsdVi(row.cost_usd)}</dd>
            <dt>Lượt chạy</dt>
            <dd className="text-right">{formatNumber(row.runs)}</dd>
          </dl>
        </TooltipContent>
      </Tooltip>
      <span className="hidden sm:block" />
    </li>
  );
}

function StatusMark({ status }: { status: BudgetStatus }) {
  if (status === "ok") return null;
  const Icon = status === "over" ? OctagonAlertIcon : TriangleAlertIcon;
  return (
    <span className={cn("flex items-center gap-1 font-medium", status === "over" ? "text-destructive" : "text-warning")}>
      <Icon className="size-3.5" aria-hidden />
      {BUDGET_STATUS_LABELS[status]}
    </span>
  );
}

function CostTable({ rows }: { rows: CostRow[] }) {
  return (
    <div className="overflow-x-auto rounded-md border">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Phòng ban</TableHead>
            <TableHead className="text-right">Tokens đã dùng</TableHead>
            <TableHead className="text-right">Ngân sách</TableHead>
            <TableHead className="text-right">% ngân sách</TableHead>
            <TableHead className="text-right">Chi phí</TableHead>
            <TableHead className="text-right">Lượt chạy</TableHead>
            <TableHead>Trạng thái</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map((row) => {
            const status = budgetStatus(row.budget_used_pct);
            return (
              <TableRow key={row.key}>
                <TableCell>{rowLabel(row)}</TableCell>
                <TableCell className="text-right tabular-nums">{formatNumber(row.tokens)}</TableCell>
                <TableCell className="text-right tabular-nums">
                  {row.budget_tokens ? formatNumber(row.budget_tokens) : "—"}
                </TableCell>
                <TableCell className="text-right tabular-nums">
                  {row.budget_used_pct !== null && row.budget_used_pct !== undefined
                    ? formatPct(row.budget_used_pct)
                    : "—"}
                </TableCell>
                <TableCell className="text-right tabular-nums">{formatUsdVi(row.cost_usd)}</TableCell>
                <TableCell className="text-right tabular-nums">{formatNumber(row.runs)}</TableCell>
                <TableCell>{status === "ok" ? "Trong ngân sách" : <StatusMark status={status} />}</TableCell>
              </TableRow>
            );
          })}
        </TableBody>
      </Table>
    </div>
  );
}
