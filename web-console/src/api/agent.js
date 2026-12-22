// 后端 API 封装：会话与简历接口（路径相对同源，dev 走 vite 代理，部署走 nginx）
import { ApiError, extractError, request, requestBlob } from "../api";
import { useAuthStore } from "../stores/auth";
import { SseParser } from "../sse";

/**
 * 构造聊天请求体：仅在传入了数组时才附加 skill_ids / kb_ids，
 * 仅在显式传入布尔值时才附加 web_search。
 * 未选择资源时保持与原行为一致——请求体不含这些字段。
 */
export function buildChatBody(sessionId, message, extra = {}) {
  const body = {};
  if (sessionId) body.session_id = sessionId;
  if (
    extra &&
    typeof extra.draft_session_id === "string" &&
    extra.draft_session_id
  ) {
    body.draft_session_id = extra.draft_session_id;
  }
  body.message = message;
  if (extra && Array.isArray(extra.skill_ids)) body.skill_ids = extra.skill_ids;
  if (extra && Array.isArray(extra.kb_ids)) body.kb_ids = extra.kb_ids;
  if (extra && Array.isArray(extra.file_refs) && extra.file_refs.length) {
    body.file_refs = extra.file_refs;
  }
  if (extra && Array.isArray(extra.session_refs) && extra.session_refs.length) {
    body.session_refs = extra.session_refs;
  }
  if (extra && extra.session_ref_messages && typeof extra.session_ref_messages === "object") {
    const selections = {};
    for (const [sessionId, ids] of Object.entries(extra.session_ref_messages)) {
      if (typeof sessionId !== "string" || !sessionId) continue;
      if (!Array.isArray(ids)) continue;
      const clean = ids.filter((id) => Number.isInteger(id));
      if (clean.length) selections[sessionId] = clean;
    }
    if (Object.keys(selections).length) body.session_ref_messages = selections;
  }
  // 图片附件：只透传可信资产引用（asset_id 或 asset_token），不透传外部 URL。
  if (extra && Array.isArray(extra.image_attachments) && extra.image_attachments.length) {
    const attachments = [];
    for (const item of extra.image_attachments) {
      if (!item || typeof item !== "object") continue;
      const entry = {};
      if (typeof item.asset_id === "string" && item.asset_id) {
        entry.asset_id = item.asset_id;
      } else if (typeof item.asset_token === "string" && item.asset_token) {
        entry.asset_token = item.asset_token;
      } else {
        continue;
      }
      if (typeof item.detail === "string" && ["auto", "low", "high"].includes(item.detail)) {
        entry.detail = item.detail;
      }
      attachments.push(entry);
    }
    if (attachments.length) body.image_attachments = attachments;
  }
  // 结构化输出：透传 response_schema 与可选重试次数。
  if (extra && extra.response_schema && typeof extra.response_schema === "object") {
    body.response_schema = extra.response_schema;
  }
  if (extra && Number.isInteger(extra.structured_retries)) {
    body.structured_retries = extra.structured_retries;
  }
  // 用户消息展示文本：保留 `/skill-name` 调用，模型仍只读剥离后的 message。
  if (
    extra &&
    typeof extra.display_message === "string" &&
    extra.display_message.trim()
  ) {
    body.display_message = extra.display_message;
  }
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

/** PATCH /api/resume/<id> body `{content}` → {success, data|error} */
export function updateResumeContent(resumeId, content) {
  return request(`/api/resume/${encodeURIComponent(resumeId)}`, {
    method: "PATCH",
    body: { content },
  });
}

// —— 通用 agent 接口（/api/agents/*）——

/** GET /api/agents → [{name, title, description, tools}] */
export function listAgents() {
  return request("/api/agents");
}

/**
 * POST /api/agents/<name>/chat/sessions → 预创建空会话
 * body `{workspace_id?}`；响应 `{session_id, workspace_id, agent}`，不创建消息/运行。
 * 粘贴附件在没有当前会话时先调用它，让上传路径从一开始就带上 session 作用域。
 */
export function createAgentSession(agent, workspaceId = "") {
  const body = {};
  if (typeof workspaceId === "string" && workspaceId) {
    body.workspace_id = workspaceId;
  }
  return request(`/api/agents/${encodeURIComponent(agent)}/chat/sessions`, {
    method: "POST",
    body,
  });
}

/** POST /api/agents/<name>/chat → 统一 run 结果（completed 或 requires_approval） */
export function sendAgentMessage(agent, sessionId, message, extra = {}) {
  return request(`/api/agents/${encodeURIComponent(agent)}/chat`, {
    method: "POST",
    body: buildChatBody(sessionId, message, extra),
  });
}

/** 流式运行的终止事件：收到任意一个即可停止读取。 */
const TERMINAL_STREAM_EVENTS = new Set(["done", "approval", "error"]);

/** 读取当前 access token：优先 Pinia；单测/未安装 Pinia 时退回 localStorage。 */
function currentAccessToken() {
  try {
    const auth = useAuthStore();
    if (auth && typeof auth.accessToken === "string" && auth.accessToken) {
      return auth.accessToken;
    }
  } catch {
    // Pinia 尚未安装（例如直接调用 API 的单测）：继续尝试 localStorage
  }
  try {
    if (typeof window === "undefined") return "";
    const raw = window.localStorage.getItem("hub_server_auth");
    if (!raw) return "";
    const data = JSON.parse(raw);
    return typeof data.accessToken === "string" ? data.accessToken : "";
  } catch {
    return "";
  }
}

/**
 * 把流式端点返回的 HTTP 错误体（普通 JSON，不是 SSE）转成 ApiError。
 * 保留 response.status，调用方可据此识别 404 会话失效。
 */
async function toStreamApiError(response) {
  let message = `请求失败（HTTP ${response.status}）`;
  let code = "";
  try {
    const data = await response.json();
    const extracted = extractError(data);
    if (extracted.message) message = extracted.message;
    if (extracted.code) code = extracted.code;
  } catch {
    // 响应体不是 JSON：使用默认消息
  }
  return new ApiError(message, response.status, code);
}

/**
 * POST /api/agents/<name>/chat/stream → 逐帧消费 SSE。
 *
 * 请求体与同步端点一致（复用 buildChatBody）。HTTP 层错误（401/404/409 等）
 * 仍是普通 JSON，非 2xx 时解析错误体并抛出 ApiError；2xx 后：
 * - `delta` / `tool_status` 实时回调；
 * - `approval` / `done` / `error` 为终止帧，收到后停止读取（坏 JSON 帧直接跳过）。
 *
 * @param {string} agent
 * @param {string} sessionId
 * @param {string} message
 * @param {object} [extra] skill_ids / kb_ids / web_search / workspace_id 等
 * @param {{signal?: AbortSignal, onEvent?: (event: {event: string, data: any, raw: string}) => void}} [options]
 * @returns {Promise<{terminated: boolean}>}
 */
export async function streamAgentMessage(agent, sessionId, message, extra = {}, options = {}) {
  const { signal, onEvent } = options || {};
  const headers = {
    Accept: "text/event-stream",
    "Content-Type": "application/json",
  };
  const token = currentAccessToken();
  if (token) headers.Authorization = `Bearer ${token}`;

  let response;
  try {
    response = await fetch(
      `/api/agents/${encodeURIComponent(agent)}/chat/stream`,
      {
        method: "POST",
        headers,
        body: JSON.stringify(buildChatBody(sessionId, message, extra)),
        signal,
      }
    );
  } catch (error) {
    if (error && error.name === "AbortError") throw error;
    throw new ApiError("网络异常，请稍后重试", 0, "network_error");
  }

  if (!response.ok) throw await toStreamApiError(response);
  if (!response.body || typeof response.body.getReader !== "function") {
    throw new ApiError("当前浏览器不支持流式响应", 0, "stream_unsupported");
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  const parser = new SseParser();
  let terminated = false;

  const dispatch = (events) => {
    for (const event of events) {
      // 坏 JSON 不影响后续帧：跳过该帧，流继续消费
      if (event.parseError) continue;
      if (typeof onEvent === "function") onEvent(event);
      if (TERMINAL_STREAM_EVENTS.has(event.event)) {
        terminated = true;
        break; // 终止帧之后的同 chunk 内容不再分发
      }
    }
  };

  try {
    while (!terminated) {
      const { done, value } = await reader.read();
      if (done) break;
      dispatch(parser.feed(decoder.decode(value, { stream: true })));
    }
    if (!terminated) {
      // 连接正常结束但还没收到终止帧：处理解码器与解析器的残留
      dispatch(parser.feed(decoder.decode()));
      dispatch(parser.flush());
    }
  } catch (error) {
    if (error && error.name === "AbortError") throw error;
    throw new ApiError("流式连接中断，请稍后重试", 0, "stream_interrupted");
  } finally {
    try {
      await reader.cancel();
    } catch {
      // 流已结束或连接已断开：忽略取消错误
    }
  }

  return { terminated };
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

/**
 * POST /api/agents/<name>/chat/session-refs/preview
 * 与发送共用解析/裁剪逻辑，返回引用预览（消息、字符数、token、是否截断）。
 */
export function previewSessionRefs(agent, payload) {
  return request(`/api/agents/${encodeURIComponent(agent)}/chat/session-refs/preview`, {
    method: "POST",
    body: payload,
  });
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

/** GET .../checkpoints → [{id, kind:"auto"|"manual", stage, label, created_at, restorable}] */
export function listCheckpoints(agent, sessionId) {
  return request(`${chatSessionPath(agent, sessionId)}/checkpoints`);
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

// —— 变更 K：会话搜索、导出、只读分享链接 ——

function enc(value) {
  return encodeURIComponent(value === null || value === undefined ? "" : String(value));
}

/** GET /api/sessions/search → {items, total, limit, offset, query} */
export function searchSessions(params = {}) {
  const query = new URLSearchParams();
  const text = typeof params.q === "string" ? params.q : "";
  if (text.trim()) query.set("q", text);
  const workspaceId = params.workspace_id ?? params.workspaceId;
  if (typeof workspaceId === "string" && workspaceId) {
    query.set("workspace_id", workspaceId);
  }
  if (typeof params.agent === "string" && params.agent) {
    query.set("agent", params.agent);
  }
  for (const key of ["from", "to"]) {
    if (typeof params[key] === "string" && params[key]) query.set(key, params[key]);
  }
  if (Number.isInteger(params.limit)) query.set("limit", String(params.limit));
  if (Number.isInteger(params.offset)) query.set("offset", String(params.offset));
  const suffix = query.toString();
  return request(`/api/sessions/search${suffix ? `?${suffix}` : ""}`);
}

/** GET .../export?format=md|json → {blob, filename}（附件下载） */
export function exportSession(agent, sessionId, format = "md") {
  return requestBlob(
    `/api/agents/${enc(agent)}/chat/${enc(sessionId)}/export?format=${enc(format)}`
  );
}

/** POST .../share-links body `{expires_in_hours?}` → 含一次性明文 token 与 url */
export function createShareLink(agent, sessionId, expiresInHours = null) {
  const body = {};
  if (expiresInHours !== null && expiresInHours !== undefined) {
    body.expires_in_hours = expiresInHours;
  }
  return request(
    `/api/agents/${enc(agent)}/chat/${enc(sessionId)}/share-links`,
    { method: "POST", body }
  );
}

/** GET .../share-links → 脱敏列表（不含 token / hash）；默认仅未撤销 */
export function listShareLinks(agent, sessionId, { includeRevoked = false } = {}) {
  const query = includeRevoked ? "?include_revoked=true" : "";
  return request(
    `/api/agents/${enc(agent)}/chat/${enc(sessionId)}/share-links${query}`
  );
}

/** DELETE .../share-links/<id> → 已撤销的脱敏链接 */
export function revokeShareLink(agent, sessionId, linkId) {
  return request(
    `/api/agents/${enc(agent)}/chat/${enc(sessionId)}/share-links/${enc(linkId)}`,
    { method: "DELETE" }
  );
}

/** GET /api/shared/sessions/<token> → 公开只读 transcript（无需鉴权） */
export function getSharedSession(token) {
  return request(`/api/shared/sessions/${enc(token)}`, { auth: false });
}


// —— 运行中补充要求（mid-run steering）——

/** GET /api/agents/<name>/chat/<sid>/steerings */
export function listSteerings(agent, sessionId) {
  return request(
    `/api/agents/${encodeURIComponent(agent)}/chat/${encodeURIComponent(sessionId)}/steerings`
  );
}

/** POST .../runs/<run_id>/steering body {content} */
export function submitSteering(agent, sessionId, runId, content) {
  return request(
    `/api/agents/${encodeURIComponent(agent)}/chat/${encodeURIComponent(sessionId)}/runs/${encodeURIComponent(runId)}/steering`,
    { method: "POST", body: { content } }
  );
}

/** DELETE .../runs/<run_id>/steering/<steering_id> */
export function withdrawSteering(agent, sessionId, runId, steeringId) {
  return request(
    `/api/agents/${encodeURIComponent(agent)}/chat/${encodeURIComponent(sessionId)}/runs/${encodeURIComponent(runId)}/steering/${encodeURIComponent(steeringId)}`,
    { method: "DELETE" }
  );
}
