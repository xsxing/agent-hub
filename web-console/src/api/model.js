// 模型配置 API
// - 管理端点（保存/读取/测试连接）在Hub Server，路径前缀 /api/admin/model-config
// - 只读选项 /api/model-config/options 在Hub Server（登录用户可用，不含 key）
// - 会话覆盖在Agent Runtime agent：/api/chat/<sid>/model-config 与 /api/resume/chat/<sid>/model-config
import { request } from "../api";

/** GET /api/model-config/options → {models:[{id,name,effort_levels}], model, provider, supports_effort, reasoning_effort, configured} */
export function getModelOptions() {
  return request("/api/model-config/options");
}

/** GET /api/model-config/providers → {providers:[{id,name,base_url,supports_effort,fallback_models}]} */
export function getModelProviders() {
  return request("/api/model-config/providers");
}

/** GET /api/admin/model-config → {base_url, api_key_masked, model, reasoning_effort, configured} */
export function getAdminModelConfig() {
  return request("/api/admin/model-config");
}

/** POST /api/admin/model-config → 同上（脱敏视图） */
export function saveAdminModelConfig(payload) {
  return request("/api/admin/model-config", { method: "POST", body: payload });
}

/** POST /api/admin/model-config/test → {models:[{id,name,effort_levels}], source:"remote"|"preset"} */
export function testModelConnection({ baseUrl, apiKey, provider }) {
  const body = { base_url: baseUrl };
  if (apiKey) body.api_key = apiKey;
  if (provider) body.provider = provider;
  return request("/api/admin/model-config/test", { method: "POST", body });
}

function sessionConfigPath(kind, sessionId, agent = "") {
  const id = encodeURIComponent(sessionId);
  if (agent) {
    return `/api/agents/${encodeURIComponent(agent)}/chat/${id}/model-config`;
  }
  const prefix = kind === "resume" ? `/api/resume/chat/${id}` : `/api/chat/${id}`;
  return `${prefix}/model-config`;
}

/** GET 会话覆盖 → {session_id, model_override, reasoning_effort_override}（null 表示用全局） */
export function getSessionModelConfig(kind, sessionId, agent = "") {
  return request(sessionConfigPath(kind, sessionId, agent));
}

/** PATCH 会话覆盖；model/reasoningEffort 传空 = 清除覆盖（回到全局） */
export function patchSessionModelConfig(kind, sessionId, { model, reasoningEffort }, agent = "") {
  return request(sessionConfigPath(kind, sessionId, agent), {
    method: "PATCH",
    body: { model: model || null, reasoning_effort: reasoningEffort || null },
  });
}
