import { describe, expect, test } from "vitest";

import {
  axisMax,
  barValueLabel,
  budgetStatus,
  formatPct,
  formatTokensCompact,
  formatUsdPrecise,
  formatUsdVi,
  gridTicks,
  monthLabel,
  scalePct,
  stepDelta,
} from "./cost-chart";

describe("cost chart helpers", () => {
  test("status thresholds: warning from 80 %, over from 100 %", () => {
    expect(budgetStatus(null)).toBe("ok");
    expect(budgetStatus(79.99)).toBe("ok");
    expect(budgetStatus(80)).toBe("warning");
    expect(budgetStatus(99.9)).toBe("warning");
    expect(budgetStatus(100)).toBe("over");
    expect(budgetStatus(140)).toBe("over");
  });

  test("axis spans 0 to max(100 %, largest value)", () => {
    expect(axisMax([12, 40, null])).toBe(100);
    expect(axisMax([])).toBe(100);
    expect(axisMax([20, 125.5])).toBe(125.5);
  });

  test("scale maps percent to plot share and clamps", () => {
    expect(scalePct(50, 100)).toBe(50);
    expect(scalePct(100, 125)).toBe(80);
    expect(scalePct(-5, 100)).toBe(0);
    expect(scalePct(200, 100)).toBe(100);
    expect(scalePct(10, 0)).toBe(0);
  });

  test("gridlines at 25/50/75/100", () => {
    expect(gridTicks(100)).toEqual([25, 50, 75, 100]);
    expect(gridTicks(130)).toEqual([25, 50, 75, 100]);
  });

  test("Vietnamese number formatting", () => {
    expect(formatTokensCompact(1_200_000)).toBe("1,2M");
    expect(formatTokensCompact(2_000_000)).toBe("2M");
    expect(formatTokensCompact(850_400)).toBe("850,4K");
    expect(formatTokensCompact(640)).toBe("640");
    expect(formatUsdVi(3.4)).toBe("$3,40");
    expect(formatUsdVi(1234.5)).toBe("$1.234,50");
    expect(formatUsdPrecise(0.01234)).toBe("$0,0123");
    expect(formatUsdPrecise(0)).toBe("$0,00");
    expect(formatPct(82.46)).toBe("82,5%");
    expect(barValueLabel({ tokens: 1_200_000, budget_tokens: 2_000_000, cost_usd: 3.4 })).toBe(
      "1,2M / 2M tokens · $3,40",
    );
    expect(monthLabel("2026-12")).toBe("12/2026");
  });

  test("step delta uses a true minus sign and one decimal", () => {
    expect(stepDelta(3, 5)).toEqual({ text: "−2,0 bước", value: -2 });
    expect(stepDelta(5.5, 5)).toEqual({ text: "+0,5 bước", value: 0.5 });
    expect(stepDelta(4, 4)).toEqual({ text: "0,0 bước", value: 0 });
    expect(stepDelta(null, 5)).toBeNull();
  });
});
