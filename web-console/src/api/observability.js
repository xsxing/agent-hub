// 管理观测与用量看板 API（Agent Runtime /api/admin/observability/*、usage/timeseries）
import { request } from "../api";

function withRange(path, { from = "", to = "" } = {}) {
  const params = new URLSearchParams();
  if (from) params.set("from", from);
  if (to) params.set("to", to);
  const query = params.toString();
  return query ? `${path}?${query}` : path;
}

/** GET /api/admin/observability/overview?from=&to= */
export function getObservabilityOverview({ from = "", to = "" } = {}) {
  return request(withRange("/api/admin/observability/overview", { from, to }));
}

/** GET /api/admin/observability/tools?from=&to= */
export function getObservabilityTools({ from = "", to = "" } = {}) {
  return request(withRange("/api/admin/observability/tools", { from, to }));
}

/** GET /api/admin/usage/timeseries?from=&to=&interval=day&group_by=model|agent|user */
export function getUsageTimeseries({
  from = "",
  to = "",
  interval = "day",
  groupBy = "model",
} = {}) {
  const params = new URLSearchParams({ interval, group_by: groupBy });
  if (from) params.set("from", from);
  if (to) params.set("to", to);
  return request(`/api/admin/usage/timeseries?${params.toString()}`);
}
