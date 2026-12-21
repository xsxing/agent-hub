import { describe, expect, it } from "vitest";
import {
  aggregateByGroup,
  aggregateDaily,
  formatCompact,
  formatMs,
  formatNumber,
  formatPercent,
  formatUsd,
  rangeForDays,
  toolSummary,
} from "./observabilityFormat";

describe("observabilityFormat", () => {
  it("formats numbers, money, percentages, latency and nulls", () => {
    expect(formatNumber(1284)).toBe("1,284");
    expect(formatNumber(null)).toBe("—");
    expect(formatCompact(1284)).toBe("1.3K");
    expect(formatCompact(12500)).toBe("12.5K");
    expect(formatCompact(2_000_000)).toBe("2M");
    expect(formatUsd(0.0202)).toBe("$0.0202");
    expect(formatUsd(null)).toBe("—");
    expect(formatPercent(0.125)).toBe("12.5%");
    expect(formatPercent(null)).toBe("—");
    expect(formatMs(120.4)).toBe("120 ms");
    expect(formatMs(1500)).toBe("1.50 s");
    expect(formatMs(null)).toBe("—");
  });

  it("builds a UTC ISO range for the last N days", () => {
    const now = new Date("2026-12-21T12:00:00.000Z");
    const range = rangeForDays(7, now);
    expect(range.to).toBe("2026-12-21T12:00:00.000Z");
    expect(range.from).toBe("2026-12-14T12:00:00.000Z");
  });

  it("aggregates timeseries rows by day and group", () => {
    const rows = [
      {
        date: "2026-12-20",
        group: "m1",
        prompt_tokens: 100,
        completion_tokens: 50,
        cost_usd: 0.01,
        calls: 1,
      },
      {
        date: "2026-12-20",
        group: "m1",
        prompt_tokens: 200,
        completion_tokens: 20,
        cost_usd: 0.02,
        calls: 2,
      },
      {
        date: "2026-12-21",
        group: "m2",
        prompt_tokens: 10,
        completion_tokens: 5,
        cost_usd: 0.005,
        calls: 1,
      },
    ];

    expect(aggregateDaily(rows)).toEqual([
      {
        date: "2026-12-20",
        prompt_tokens: 300,
        completion_tokens: 70,
        tokens: 370,
        cost_usd: 0.03,
        calls: 3,
      },
      {
        date: "2026-12-21",
        prompt_tokens: 10,
        completion_tokens: 5,
        tokens: 15,
        cost_usd: 0.005,
        calls: 1,
      },
    ]);

    const byGroup = aggregateByGroup(rows);
    expect(byGroup.map((row) => row.group)).toEqual(["m1", "m2"]);
    expect(byGroup[0].cost_usd).toBeCloseTo(0.03);
    expect(byGroup[0].calls).toBe(3);

    expect(toolSummary([{ calls: 10, failures: 1 }, { calls: 5, failures: 0 }])).toEqual({
      calls: 15,
      failures: 1,
      failureRate: 1 / 15,
    });
  });
});
