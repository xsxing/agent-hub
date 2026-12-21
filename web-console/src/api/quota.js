// 用量与配额 API（Agent Runtime；管理员端点为 /api/admin/*）
import { request } from "../api";

/** GET /api/usage/me → {daily:{tokens_used,cost_used,token_limit,cost_limit,resets_at}, monthly:{...}} */
export function getMyUsage() {
  return request("/api/usage/me");
}

/** GET /api/admin/quotas → {quotas:[{user_id,period,token_limit,cost_limit_usd}]} */
export function getAdminQuotas() {
  return request("/api/admin/quotas");
}

function quotaBody({ period, tokenLimit, costLimit }) {
  return {
    period,
    token_limit: tokenLimit === "" || tokenLimit === null ? null : Number(tokenLimit),
    cost_limit_usd: costLimit === "" || costLimit === null ? null : Number(costLimit),
  };
}

/** PUT /api/admin/quotas/global */
export function setGlobalQuota(payload) {
  return request("/api/admin/quotas/global", {
    method: "PUT",
    body: quotaBody(payload),
  });
}

/** PUT /api/admin/quotas/users/<user_id> */
export function setUserQuota(userId, payload) {
  return request(`/api/admin/quotas/users/${encodeURIComponent(userId)}`, {
    method: "PUT",
    body: quotaBody(payload),
  });
}

/** GET /api/admin/prices */
export function getAdminPrices() {
  return request("/api/admin/prices");
}

/** PUT /api/admin/prices */
export function saveAdminPrice(payload) {
  const body = {
    provider: payload.provider,
    model: payload.model,
    input_per_1m: Number(payload.inputPer1m) || 0,
    output_per_1m: Number(payload.outputPer1m) || 0,
  };
  if (payload.cacheHitPer1m !== "" && payload.cacheHitPer1m !== null) {
    body.cache_hit_per_1m = Number(payload.cacheHitPer1m);
  }
  return request("/api/admin/prices", { method: "PUT", body });
}

/** GET /api/admin/usage/summary?group_by=...&from=...&to=... */
export function getUsageSummary({ groupBy = "model", from = "", to = "" } = {}) {
  const params = new URLSearchParams({ group_by: groupBy });
  if (from) params.set("from", from);
  if (to) params.set("to", to);
  return request(`/api/admin/usage/summary?${params.toString()}`);
}
