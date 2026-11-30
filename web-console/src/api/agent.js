// 后端 API 封装：会话与简历接口（路径相对同源，dev 走 vite 代理，部署走 nginx）
import { request } from "../api";

/**
 * 构造聊天请求体：仅在传入了数组时才附加 skill_ids / kb_ids。
 * 未选择资源时保持与原行为一致——请求体不含这两个字段。
 */
function buildChatBody(sessionId, message, extra = {}) {
  const body = {};
  if (sessionId) body.session_id = sessionId;
  body.message = message;
  if (extra && Array.isArray(extra.skill_ids)) body.skill_ids = extra.skill_ids;
  if (extra && Array.isArray(extra.kb_ids)) body.kb_ids = extra.kb_ids;
  return body;
}

/** POST /api/agents/chat/chat → {session_id, reply} */
export function sendChatMessage(sessionId, message, extra = {}) {
  return request("/api/agents/chat/chat", {
    method: "POST",
    body: buildChatBody(sessionId, message, extra),
  });
}

/** GET /api/agents/chat/chat/<sid>/messages → [{role, content, created_at}] */
export function getChatMessages(sessionId) {
  return request(`/api/agents/chat/chat/${encodeURIComponent(sessionId)}/messages`);
}

/** POST /api/agents/resume/chat → {session_id, reply} */
export function sendResumeChatMessage(sessionId, message, extra = {}) {
  return request("/api/agents/resume/chat", {
    method: "POST",
    body: buildChatBody(sessionId, message, extra),
  });
}

/** GET /api/agents/resume/chat/<sid>/messages → [{role, content, created_at}] */
export function getResumeChatMessages(sessionId) {
  return request(`/api/agents/resume/chat/${encodeURIComponent(sessionId)}/messages`);
}

/** GET /api/resume/list → {success, data: [{id, title, created_at, updated_at}]} */
export function listResumes() {
  return request("/api/resume/list");
}

/** GET /api/resume/<id> → {success, data: {...}} 或 {success: false, error} */
export function getResume(id) {
  return request(`/api/resume/${encodeURIComponent(id)}`);
}

/** DELETE /api/resume/<id> → {success, data|error} */
export function deleteResume(id) {
  return request(`/api/resume/${encodeURIComponent(id)}`, { method: "DELETE" });
}

// —— 通用 agent 接口（/api/agents/*）——

/** GET /api/agents → [{name, title, description, tools}] */
export function listAgents() {
  return request("/api/agents");
}

/** POST /api/agents/<name>/chat → {session_id, reply, suggested_actions?} */
export function sendAgentMessage(agent, sessionId, message, extra = {}) {
  const body = sessionId ? { session_id: sessionId, message } : { message };
  if (Array.isArray(extra.skill_ids)) body.skill_ids = extra.skill_ids;
  if (Array.isArray(extra.kb_ids)) body.kb_ids = extra.kb_ids;
  return request(`/api/agents/${encodeURIComponent(agent)}/chat`, {
    method: "POST",
    body,
  });
}

/** GET /api/agents/<name>/chat/<sid>/resources → {skill_ids, skills} */
export function getAgentResources(agent, sessionId) {
  return request(
    `/api/agents/${encodeURIComponent(agent)}/chat/${encodeURIComponent(sessionId)}/resources`
  );
}

/**
 * PATCH /api/agents/<name>/chat/<sid>/resources（会话级资源绑定）
 *
 * resources 支持两种形式：
 * - `{ skillIds, kbIds }`：只提交实际提供的数组（可只提交其中一个）；
 * - 技能 id 数组（旧调用形式）：等价于 `{ skillIds: resources }`。
 * 未提供的字段不会进入请求体。
 */
export function updateAgentResources(agent, sessionId, resources) {
  const body = {};
  if (Array.isArray(resources)) {
    body.skill_ids = resources;
  } else if (resources && typeof resources === "object") {
    const skillIds = Array.isArray(resources.skillIds)
      ? resources.skillIds
      : resources.skill_ids;
    const kbIds = Array.isArray(resources.kbIds)
      ? resources.kbIds
      : resources.kb_ids;
    if (Array.isArray(skillIds)) body.skill_ids = skillIds;
    if (Array.isArray(kbIds)) body.kb_ids = kbIds;
  }
  return request(
    `/api/agents/${encodeURIComponent(agent)}/chat/${encodeURIComponent(sessionId)}/resources`,
    { method: "PATCH", body }
  );
}

/** GET /api/agents/chat/chat/<sid>/resources（聊天页会话资源便捷封装） */
export function getChatResources(sessionId) {
  return getAgentResources("chat", sessionId);
}

/** GET /api/agents/<name>/chat/<sid>/messages → [{role, content, created_at}] */
export function getAgentMessages(agent, sessionId) {
  return request(
    `/api/agents/${encodeURIComponent(agent)}/chat/${encodeURIComponent(sessionId)}/messages`
  );
}

/** POST /api/agents/<name>/chat/<sid>/cancel → {cancelled} */
export function cancelAgentRun(agent, sessionId) {
  return request(
    `/api/agents/${encodeURIComponent(agent)}/chat/${encodeURIComponent(sessionId)}/cancel`,
    { method: "POST" }
  );
}

/** GET /api/agents/<name>/chat/<sid>/events?after_id=&limit= */
export function getAgentEvents(agent, sessionId, { afterId = 0, limit = 100 } = {}) {
  const id = encodeURIComponent(sessionId);
  const query = `after_id=${encodeURIComponent(afterId)}&limit=${encodeURIComponent(limit)}`;
  return request(`/api/agents/${encodeURIComponent(agent)}/chat/${id}/events?${query}`);
}

/** GET /api/agents/<name>/chat/<sid>/usage */
export function getAgentUsage(agent, sessionId) {
  return request(
    `/api/agents/${encodeURIComponent(agent)}/chat/${encodeURIComponent(sessionId)}/usage`
  );
}
