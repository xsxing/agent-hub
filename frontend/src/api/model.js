// 模型配置 API
// - 管理端点（保存/读取/测试连接）在项目一，路径前缀 /api/admin/model-config
// - 只读选项 /api/model-config/options 在项目一（登录用户可用，不含 key）
// - 会话覆盖在项目三 agent：/api/chat/<sid>/model-config 与 /api/resume/chat/<sid>/model-config
import { request } from "../api";

/** GET /api/model-config/options → {models:[{id,name,effort_levels}], reasoning_effort, configured} */
export function getModelOptions() {
  return request("/api/model-config/options");
}

/** GET /api/admin/model-config → {base_url, api_key_masked, model, reasoning_effort, configured} */
export function getAdminModelConfig() {
  return request("/api/admin/model-config");
}

/** POST /api/admin/model-config → 同上（脱敏视图） */
export function saveAdminModelConfig(payload) {
  return request("/api/admin/model-config", { method: "POST", body: payload });
}

/** POST /api/admin/model-config/test → {models:[{id,name,effort_levels}]}（失败抛 ApiError） */
export function testModelConnection({ baseUrl, apiKey }) {
  const body = { base_url: baseUrl };
  if (apiKey) body.api_key = apiKey;
  return request("/api/admin/model-config/test", { method: "POST", body });
}

function sessionConfigPath(kind, sessionId) {
  const id = encodeURIComponent(sessionId);
  const prefix = kind === "resume" ? `/api/resume/chat/${id}` : `/api/chat/${id}`;
  return `${prefix}/model-config`;
}

/** GET 会话覆盖 → {session_id, model_override, reasoning_effort_override}（null 表示用全局） */
export function getSessionModelConfig(kind, sessionId) {
  return request(sessionConfigPath(kind, sessionId));
}

/** PATCH 会话覆盖；model/reasoningEffort 传空 = 清除覆盖（回到全局） */
export function patchSessionModelConfig(kind, sessionId, { model, reasoningEffort }) {
  return request(sessionConfigPath(kind, sessionId), {
    method: "PATCH",
    body: { model: model || null, reasoning_effort: reasoningEffort || null },
  });
}
