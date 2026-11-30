// Memory 管理 API（用户级长期记忆，路径相对同源）
//
// - GET    /api/memories               → 当前用户 memory 列表
// - POST   /api/memories               → 手动新增
// - PATCH  /api/memories/<id>          → 编辑内容/分类或启停
// - DELETE /api/memories/<id>          → 删除
// - GET    /api/memories/settings      → 记忆总开关
// - PATCH  /api/memories/settings      → 更新总开关 {enabled}
import { request } from "../api";

/** GET /api/memories → {items: [{id, kind, content, confidence, status, ...}], total, ...} */
export function listMemories({ limit = 200 } = {}) {
  const query = limit ? `?limit=${encodeURIComponent(limit)}` : "";
  return request(`/api/memories${query}`);
}

/** POST /api/memories body `{kind, content}` → 新建的 memory */
export function createMemory({ kind, content }) {
  return request("/api/memories", {
    method: "POST",
    body: { kind, content },
  });
}

/** PATCH /api/memories/<id> body `{kind?, content?, status?}` → 更新后的 memory */
export function updateMemory(id, patch) {
  return request(`/api/memories/${encodeURIComponent(id)}`, {
    method: "PATCH",
    body: patch,
  });
}

/** DELETE /api/memories/<id> */
export function deleteMemory(id) {
  return request(`/api/memories/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
}

/** GET /api/memories/settings → {enabled} */
export function getMemorySettings() {
  return request("/api/memories/settings");
}

/** PATCH /api/memories/settings body `{enabled}` → {enabled} */
export function updateMemorySettings(enabled) {
  return request("/api/memories/settings", {
    method: "PATCH",
    body: { enabled },
  });
}
