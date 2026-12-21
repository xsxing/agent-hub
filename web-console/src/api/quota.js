// 用量与配额 API（Agent Runtime；管理员端点为 /api/admin/*）
import { request } from "../api";

/** GET /api/usage/me → {daily:{tokens_used,token_limit,resets_at}, monthly:{...}} */
export function getMyUsage() {
  return request("/api/usage/me");
}

/** GET /api/admin/quotas → {quotas:[{user_id,period,token_limit}]} */
export function getAdminQuotas() {
  return request("/api/admin/quotas");
}

function quotaBody({ period, tokenLimit }) {
  return {
    period,
    token_limit: tokenLimit === "" || tokenLimit === null ? null : Number(tokenLimit),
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

/** GET /api/admin/usage/summary?group_by=...&from=...&to=... */
export function getUsageSummary({ groupBy = "model", from = "", to = "" } = {}) {
  const params = new URLSearchParams({ group_by: groupBy });
  if (from) params.set("from", from);
  if (to) params.set("to", to);
  return request(`/api/admin/usage/summary?${params.toString()}`);
}
