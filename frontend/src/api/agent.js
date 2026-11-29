// 后端 API 封装：会话与简历接口（路径相对同源，dev 走 vite 代理，部署走 nginx）
import { request } from "../api";

/** POST /api/chat → {session_id, reply} */
export function sendChatMessage(sessionId, message) {
  return request("/api/chat", {
    method: "POST",
    body: sessionId ? { session_id: sessionId, message } : { message },
  });
}

/** GET /api/chat/<sid>/messages → [{role, content, created_at}] */
export function getChatMessages(sessionId) {
  return request(`/api/chat/${encodeURIComponent(sessionId)}/messages`);
}

/** POST /api/resume/chat → {session_id, reply} */
export function sendResumeChatMessage(sessionId, message) {
  return request("/api/resume/chat", {
    method: "POST",
    body: sessionId ? { session_id: sessionId, message } : { message },
  });
}

/** GET /api/resume/chat/<sid>/messages → [{role, content, created_at}] */
export function getResumeChatMessages(sessionId) {
  return request(`/api/resume/chat/${encodeURIComponent(sessionId)}/messages`);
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

/** PATCH /api/agents/<name>/chat/<sid>/resources（会话级技能绑定） */
export function updateAgentResources(agent, sessionId, skillIds) {
  return request(
    `/api/agents/${encodeURIComponent(agent)}/chat/${encodeURIComponent(sessionId)}/resources`,
    { method: "PATCH", body: { skill_ids: skillIds } }
  );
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
