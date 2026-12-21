// 观测看板的数据整形与格式化纯函数（便于单测，不依赖 Vue）。

export function formatNumber(value) {
  const number = Number(value);
  if (value === null || value === undefined || !Number.isFinite(number)) return "—";
  return number.toLocaleString("zh-CN");
}

export function formatCompact(value) {
  const number = Number(value);
  if (value === null || value === undefined || !Number.isFinite(number)) return "—";
  const abs = Math.abs(number);
  if (abs >= 1_000_000) return `${trimZero(number / 1_000_000)}M`;
  if (abs >= 10_000) return `${trimZero(number / 1_000)}K`;
  if (abs >= 1_000) return `${trimZero(number / 1_000)}K`;
  return Number.isInteger(number) ? String(number) : trimZero(number);
}

function trimZero(number) {
  return String(Number(number.toFixed(1)));
}

export function formatUsd(value, digits = 4) {
  const number = Number(value);
  if (value === null || value === undefined || !Number.isFinite(number)) return "—";
  return `$${number.toFixed(digits)}`;
}

export function formatUsdTick(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return "—";
  if (Math.abs(number) >= 1) return `$${number.toFixed(2)}`;
  if (number === 0) return "$0";
  return `$${Number(number.toPrecision(2))}`;
}

export function formatPercent(rate, digits = 1) {
  const number = Number(rate);
  if (rate === null || rate === undefined || !Number.isFinite(number)) return "—";
  return `${(number * 100).toFixed(digits)}%`;
}

export function formatMs(value) {
  const number = Number(value);
  if (value === null || value === undefined || !Number.isFinite(number)) return "—";
  if (number >= 1000) return `${(number / 1000).toFixed(2)} s`;
  return `${Math.round(number)} ms`;
}

/** 近 N 天（含当前时刻）的 ISO 8601 UTC 区间。 */
export function rangeForDays(days, now = new Date()) {
  const end = new Date(now);
  const start = new Date(end.getTime() - Number(days) * 24 * 60 * 60 * 1000);
  return { from: start.toISOString(), to: end.toISOString() };
}

/** 把 timeseries 行按日期聚合（供趋势图/总趋势）。 */
export function aggregateDaily(rows = []) {
  const buckets = new Map();
  for (const row of rows || []) {
    const date = String(row.date || "");
    if (!date) continue;
    const bucket = buckets.get(date) || {
      date,
      prompt_tokens: 0,
      completion_tokens: 0,
      tokens: 0,
      cost_usd: 0,
      calls: 0,
    };
    const prompt = Number(row.prompt_tokens) || 0;
    const completion = Number(row.completion_tokens) || 0;
    const cost = Number(row.cost_usd) || 0;
    bucket.prompt_tokens += prompt;
    bucket.completion_tokens += completion;
    bucket.tokens += prompt + completion;
    bucket.cost_usd += cost;
    bucket.calls += Number(row.calls) || 0;
    buckets.set(date, bucket);
  }
  return [...buckets.values()].sort((a, b) => a.date.localeCompare(b.date));
}

/** 把 timeseries 行按模型/agent/用户聚合（成本表）。 */
export function aggregateByGroup(rows = []) {
  const buckets = new Map();
  for (const row of rows || []) {
    const key = String(row.group ?? "unknown");
    const bucket = buckets.get(key) || {
      group: row.group ?? "unknown",
      prompt_tokens: 0,
      completion_tokens: 0,
      cost_usd: 0,
      calls: 0,
    };
    bucket.prompt_tokens += Number(row.prompt_tokens) || 0;
    bucket.completion_tokens += Number(row.completion_tokens) || 0;
    bucket.cost_usd += Number(row.cost_usd) || 0;
    bucket.calls += Number(row.calls) || 0;
    buckets.set(key, bucket);
  }
  return [...buckets.values()].sort(
    (a, b) =>
      b.cost_usd - a.cost_usd ||
      String(a.group).localeCompare(String(b.group))
  );
}

export function toolSummary(tools = []) {
  let calls = 0;
  let failures = 0;
  for (const row of tools || []) {
    calls += Number(row.calls) || 0;
    failures += Number(row.failures) || 0;
  }
  return {
    calls,
    failures,
    failureRate: calls > 0 ? failures / calls : 0,
  };
}
