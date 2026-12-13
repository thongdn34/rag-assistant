import type { CostRow } from "@/lib/api/types";

/** Budget share (%) at which a department is flagged. */
export const WARNING_PCT = 80;
export const OVER_PCT = 100;

export type BudgetStatus = "ok" | "warning" | "over";

export const BUDGET_STATUS_LABELS: Record<Exclude<BudgetStatus, "ok">, string> = {
  warning: "Sắp hết",
  over: "Vượt ngân sách",
};

export function budgetStatus(pct: number | null | undefined): BudgetStatus {
  if (typeof pct !== "number" || Number.isNaN(pct)) return "ok";
  if (pct >= OVER_PCT) return "over";
  if (pct >= WARNING_PCT) return "warning";
  return "ok";
}

/** Upper bound of the x axis (in %): 100 % or the largest value when a department is over budget. */
export function axisMax(pcts: readonly (number | null | undefined)[]): number {
  return Math.max(100, ...pcts.map((p) => (typeof p === "number" && Number.isFinite(p) ? p : 0)));
}

/** Position of `pct` on a 0…`max` axis as a 0–100 share of the plot width (clamped). */
export function scalePct(pct: number, max: number): number {
  if (max <= 0) return 0;
  return Math.min(100, Math.max(0, (pct / max) * 100));
}

/** Gridlines at 25/50/75/100 % (those within the axis). */
export function gridTicks(max: number): number[] {
  return [25, 50, 75, 100].filter((tick) => tick <= max);
}

const oneDecimal = new Intl.NumberFormat("vi-VN", { maximumFractionDigits: 1 });
const fixedOneDecimal = new Intl.NumberFormat("vi-VN", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const usd = new Intl.NumberFormat("vi-VN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const integer = new Intl.NumberFormat("vi-VN");

/** Compact token count with a Vietnamese decimal comma: `1,2M`, `850,4K`, `640`. */
export function formatTokensCompact(tokens: number): string {
  const abs = Math.abs(tokens);
  if (abs >= 1_000_000) return `${oneDecimal.format(tokens / 1_000_000)}M`;
  if (abs >= 1_000) return `${oneDecimal.format(tokens / 1_000)}K`;
  return integer.format(tokens);
}

/** `$3,40` (two decimals, Vietnamese separators). */
export const formatUsdVi = (value: number) => `$${usd.format(value)}`;

const usdPrecise = new Intl.NumberFormat("vi-VN", { minimumFractionDigits: 2, maximumFractionDigits: 4 });

/** Per-run costs are cents or less: `$0,0123` (2–4 decimals). */
export const formatUsdPrecise = (value: number) => `$${usdPrecise.format(value)}`;

/** `82,5%`. */
export const formatPct = (value: number) => `${oneDecimal.format(value)}%`;

/** Direct bar-end label: `1,2M / 2M tokens · $3,40`. */
export function barValueLabel(row: Pick<CostRow, "tokens" | "budget_tokens" | "cost_usd">): string {
  const budget = row.budget_tokens ? ` / ${formatTokensCompact(row.budget_tokens)}` : "";
  return `${formatTokensCompact(row.tokens)}${budget} tokens · ${formatUsdVi(row.cost_usd)}`;
}

/** `2026-12` → `12/2026`. */
export function monthLabel(month: string): string {
  const match = /^(\d{4})-(\d{2})$/.exec(month);
  return match ? `${match[2]}/${match[1]}` : month;
}

/** Average steps with a skill minus without: `−2,0 bước` (true minus sign), `+0,5 bước`; null when unknown. */
export function stepDelta(
  withSkill: number | null,
  withoutSkill: number | null,
): { text: string; value: number } | null {
  if (withSkill === null || withoutSkill === null) return null;
  const value = Math.round((withSkill - withoutSkill) * 10) / 10;
  const sign = value < 0 ? "−" : value > 0 ? "+" : "";
  return { text: `${sign}${fixedOneDecimal.format(Math.abs(value))} bước`, value };
}

/** Cost with a skill relative to without: `−12%`, `+8%`; null when unknown or the baseline is zero. */
export function costDelta(
  withSkill: number | null,
  withoutSkill: number | null,
): { text: string; value: number } | null {
  if (withSkill === null || withoutSkill === null || withoutSkill === 0) return null;
  const value = Math.round(((withSkill - withoutSkill) / withoutSkill) * 100);
  const sign = value < 0 ? "−" : value > 0 ? "+" : "";
  return { text: `${sign}${Math.abs(value)}% chi phí`, value };
}
