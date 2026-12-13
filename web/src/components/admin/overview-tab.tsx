"use client";

import { useQuery } from "@tanstack/react-query";

import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { costDelta, formatPct, formatUsdPrecise, stepDelta } from "@/lib/admin/cost-chart";
import { getCostsByDepartment, getMetrics } from "@/lib/api/endpoints";
import type { Metrics, TaskTypeMetrics } from "@/lib/api/types";
import { formatNumber } from "@/lib/format";
import { cn } from "@/lib/utils";

import { QueryState } from "./common";
import { CostChart } from "./cost-chart";

const oneDecimal = new Intl.NumberFormat("vi-VN", { minimumFractionDigits: 1, maximumFractionDigits: 1 });

export function OverviewTab() {
  const metrics = useQuery({ queryKey: ["admin", "metrics"], queryFn: () => getMetrics() });
  const costs = useQuery({ queryKey: ["admin", "costs", "department"], queryFn: () => getCostsByDepartment() });
  return (
    <div className="grid gap-8">
      <QueryState pending={metrics.isPending} error={metrics.error} empty={false} emptyText="">
        {metrics.data && (
          <>
            <KpiRow metrics={metrics.data} />
            <SkillImpact rows={metrics.data.task_types} />
          </>
        )}
      </QueryState>
      <QueryState pending={costs.isPending} error={costs.error} empty={false} emptyText="">
        {costs.data && <CostChart costs={costs.data} />}
      </QueryState>
    </div>
  );
}

function KpiRow({ metrics }: { metrics: Metrics }) {
  const decided = metrics.approvals_approved + metrics.approvals_rejected;
  const tiles = [
    {
      label: "Lượt chạy",
      value: formatNumber(metrics.runs),
      note: `${formatNumber(metrics.completed_runs)} hoàn thành`,
    },
    {
      label: "Bước trung bình",
      value: metrics.avg_steps !== null ? oneDecimal.format(metrics.avg_steps) : "—",
      note: "bước công cụ mỗi lượt",
    },
    {
      label: "Chi phí trung bình/lượt",
      value: metrics.avg_cost_usd !== null ? formatUsdPrecise(metrics.avg_cost_usd) : "—",
      note: "USD, giá model",
    },
    {
      label: "Tỷ lệ duyệt",
      value: metrics.approval_rate !== null ? formatPct(metrics.approval_rate * 100) : "—",
      note:
        decided > 0
          ? `${formatNumber(metrics.approvals_approved)} duyệt / ${formatNumber(metrics.approvals_rejected)} từ chối`
          : "chưa có quyết định",
    },
  ];
  return (
    <section aria-label="Chỉ số chính" className="grid gap-3">
      <p className="text-xs text-muted-foreground">Toàn thời gian</p>
      <dl className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {tiles.map((tile) => (
          <div key={tile.label} className="grid gap-1 rounded-lg border p-4">
            <dt className="text-muted-foreground">{tile.label}</dt>
            <dd className="text-2xl font-semibold tracking-tight tabular-nums">{tile.value}</dd>
            <dd className="text-xs text-muted-foreground">{tile.note}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

function impactCell(steps: number | null, cost: number | null, runs: number) {
  if (steps === null || runs === 0) return <span className="text-muted-foreground">—</span>;
  return (
    <>
      {oneDecimal.format(steps)} bước{" "}
      <span className="text-muted-foreground">(n = {formatNumber(runs)})</span>
      {cost !== null && <span className="block text-muted-foreground">{formatUsdPrecise(cost)}</span>}
    </>
  );
}

function Delta({ delta }: { delta: { text: string; value: number } }) {
  return <span className={cn("block", delta.value < 0 && "text-success")}>{delta.text}</span>;
}

function SkillImpact({ rows }: { rows: TaskTypeMetrics[] }) {
  return (
    <section aria-labelledby="skill-impact-title" className="grid gap-3">
      <div>
        <h2 id="skill-impact-title" className="font-semibold">
          Có và không dùng kỹ năng
        </h2>
        <p className="text-xs text-muted-foreground">
          Số bước công cụ và chi phí trung bình của lượt chạy hoàn thành, theo loại tác vụ.
        </p>
      </div>
      {rows.length === 0 ? (
        <p className="rounded-lg border bg-muted/40 p-4 text-muted-foreground">
          Chưa có dữ liệu: cần lượt chạy hoàn thành có loại tác vụ (sau khi duyệt kỹ năng).
        </p>
      ) : (
        <div className="overflow-x-auto rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Loại tác vụ</TableHead>
                <TableHead className="text-right">Có kỹ năng</TableHead>
                <TableHead className="text-right">Không kỹ năng</TableHead>
                <TableHead className="text-right">Chênh lệch</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((row) => {
                const steps = stepDelta(row.avg_steps_with_skill, row.avg_steps_without_skill);
                const cost = costDelta(row.avg_cost_usd_with_skill, row.avg_cost_usd_without_skill);
                return (
                  <TableRow key={row.task_type}>
                    <TableCell className="font-medium">{row.task_type}</TableCell>
                    <TableCell className="text-right tabular-nums">
                      {impactCell(row.avg_steps_with_skill, row.avg_cost_usd_with_skill, row.runs_with_skill)}
                    </TableCell>
                    <TableCell className="text-right tabular-nums">
                      {impactCell(
                        row.avg_steps_without_skill,
                        row.avg_cost_usd_without_skill,
                        row.runs_without_skill,
                      )}
                    </TableCell>
                    <TableCell className="text-right font-medium tabular-nums">
                      {steps ? <Delta delta={steps} /> : "—"}
                      {cost && <Delta delta={cost} />}
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </div>
      )}
    </section>
  );
}
