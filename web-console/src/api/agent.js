// 后端 API 封装：会话与简历接口（路径相对同源，dev 走 vite 代理，部署走 nginx）
import { request } from "../api";

/**
 * 构造聊天请求体：仅在传入了数组时才附加 skill_ids / kb_ids，
 * 仅在显式传入布尔值时才附加 web_search。
 * 未选择资源时保持与原行为一致——请求体不含这些字段。
 */
export function buildChatBody(sessionId, message, extra = {}) {
  const body = {};
  if (sessionId) body.session_id = sessionId;
  body.message = message;
  if (extra && Array.isArray(extra.skill_ids)) body.skill_ids = extra.skill_ids;
  if (extra && Array.isArray(extra.kb_ids)) body.kb_ids = extra.kb_ids;
  if (extra && typeof extra.web_search === "boolean") {
    body.web_search = extra.web_search;
  }
  if (extra && typeof extra.web_search_provider === "string" && extra.web_search_provider) {
    body.web_search_provider = extra.web_search_provider;
  }
  // 工作区归属（design.md D3）：新会话首次发送时带 workspace_id；
  // 已有会话由后端校验必须与所属工作区一致。
  if (extra && typeof extra.workspace_id === "string" && extra.workspace_id) {
    body.workspace_id = extra.workspace_id;
  }
  return body;
}

/**
 * POST /api/agents/chat/chat → 统一 run 结果
 * `{run_id, session_id, status:"completed", reply, suggested_actions?}` 或
 * `{run_id, session_id, status:"requires_approval", approval:{id, tool, arguments_summary, expires_at}}`
 */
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

/** POST /api/agents/resume/chat → 统一 run 结果（形状同 sendChatMessage） */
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

/**
 * POST /api/resume/<id>/photo body `{asset_id}`
 * 设置简历照片（传空字符串清除）。响应直接是 Hub 的简历 dict（含
 * `photo_asset_id`），不包 `{success, data}` 信封；调用方目前不使用返回值。
 */
export function setResumePhoto(resumeId, assetId) {
  return request(`/api/resume/${encodeURIComponent(resumeId)}/photo`, {
    method: "POST",
    body: { asset_id: assetId },
  });
}

// —— 通用 agent 接口（/api/agents/*）——

/** GET /api/agents → [{name, title, description, tools}] */
export function listAgents() {
  return request("/api/agents");
}

/** POST /api/agents/<name>/chat → 统一 run 结果（completed 或 requires_approval） */
export function sendAgentMessage(agent, sessionId, message, extra = {}) {
  const body = sessionId ? { session_id: sessionId, message } : { message };
  if (Array.isArray(extra.skill_ids)) body.skill_ids = extra.skill_ids;
  if (Array.isArray(extra.kb_ids)) body.kb_ids = extra.kb_ids;
  if (typeof extra.web_search === "boolean") body.web_search = extra.web_search;
  if (typeof extra.web_search_provider === "string" && extra.web_search_provider) {
    body.web_search_provider = extra.web_search_provider;
  }
  // 工作区归属：新会话首次发送时带 workspace_id（design.md D3）
  if (typeof extra.workspace_id === "string" && extra.workspace_id) {
    body.workspace_id = extra.workspace_id;
  }
  return request(`/api/agents/${encodeURIComponent(agent)}/chat`, {
    method: "POST",
    body,
  });
}

/** GET /api/agents/<name>/chat/<sid>/resources → {skill_ids, skills, kb_ids, knowledge_bases, web_search} */
export function getAgentResources(agent, sessionId) {
  return request(
    `/api/agents/${encodeURIComponent(agent)}/chat/${encodeURIComponent(sessionId)}/resources`
  );
}

/**
 * PATCH /api/agents/<name>/chat/<sid>/resources（会话级资源绑定）
 *
 * resources 支持两种形式：
 * - `{ skillIds, kbIds, webSearch }`：只提交实际提供的字段；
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
    const webSearch =
      typeof resources.webSearch === "boolean"
        ? resources.webSearch
        : resources.web_search;
    if (Array.isArray(skillIds)) body.skill_ids = skillIds;
    if (Array.isArray(kbIds)) body.kb_ids = kbIds;
    if (typeof webSearch === "boolean") body.web_search = webSearch;
    const providerKey = Object.prototype.hasOwnProperty.call(
      resources,
      "webSearchProvider"
    )
      ? "webSearchProvider"
      : Object.prototype.hasOwnProperty.call(resources, "web_search_provider")
        ? "web_search_provider"
        : "";
    if (providerKey) {
      const provider = resources[providerKey];
      body.web_search_provider =
        typeof provider === "string" && provider ? provider : null;
    }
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

// —— 会话级扩展端点：审批 / checkpoint / 上下文 ——
// 统一以 agent + session_id 定位，返回体形状见 design.md D6。

function chatSessionPath(agent, sessionId) {
  return `/api/agents/${encodeURIComponent(agent)}/chat/${encodeURIComponent(sessionId)}`;
}

/**
 * GET .../approvals?status=pending → [{id, tool, arguments_summary, expires_at}]
 * 页面刷新后用于恢复待审批卡片。
 */
export function listApprovals(agent, sessionId, { status = "pending" } = {}) {
  const query = status ? `?status=${encodeURIComponent(status)}` : "";
  return request(`${chatSessionPath(agent, sessionId)}/approvals${query}`);
}

/**
 * POST .../approvals/<approval_id> → 同一 run 结果
 * body `{decision: "approve"|"reject", reason?}`；返回 completed 或下一次 requires_approval。
 */
export function decideApproval(agent, sessionId, approvalId, decision, reason = "") {
  const body = { decision };
  if (typeof reason === "string" && reason.trim()) body.reason = reason.trim();
  return request(
    `${chatSessionPath(agent, sessionId)}/approvals/${encodeURIComponent(approvalId)}`,
    { method: "POST", body }
  );
}

/** GET .../checkpoints → [{id, kind:"auto"|"manual", label, created_at, restorable}] */
export function listCheckpoints(agent, sessionId) {
  return request(`${chatSessionPath(agent, sessionId)}/checkpoints`);
}

/** POST .../checkpoints body `{label?}` → 新建的手动 checkpoint */
export function createCheckpoint(agent, sessionId, label = "") {
  const body = {};
  if (typeof label === "string" && label.trim()) body.label = label.trim();
  return request(`${chatSessionPath(agent, sessionId)}/checkpoints`, {
    method: "POST",
    body,
  });
}

/**
 * POST .../checkpoints/<id>/restore → 回退结果
 * 显式确认（D9）：body 与 query 都带 confirm=true，兼容后端的任一读取方式。
 */
export function restoreCheckpoint(agent, sessionId, checkpointId) {
  return request(
    `${chatSessionPath(agent, sessionId)}/checkpoints/${encodeURIComponent(checkpointId)}/restore?confirm=true`,
    { method: "POST", body: { confirm: true } }
  );
}

/** GET .../context → 上下文占用、触发阈值与 active 摘要 */
export function getAgentContext(agent, sessionId) {
  return request(`${chatSessionPath(agent, sessionId)}/context`);
}

/**
 * PATCH .../title body `{title}` → 更新后的会话元数据。
 * 标题 trim 后必须为 1..80 字符（design.md D4）。
 */
export function renameSession(agent, sessionId, title) {
  return request(`${chatSessionPath(agent, sessionId)}/title`, {
    method: "PATCH",
    body: { title },
  });
}
