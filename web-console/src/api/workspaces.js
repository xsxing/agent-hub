// 工作区 API：工作区 CRUD、会话归属/移动、工作区文件管理（design.md D3/D4）。
//
// 所有路径相对同源：dev 走 vite 代理，部署走 nginx；鉴权与错误交给 api.js 的
// request / requestForm / requestBlob 处理。
import { request, requestForm, requestBlob } from "../api";

function enc(value) {
  return encodeURIComponent(value === null || value === undefined ? "" : String(value));
}

/** 拼查询串：undefined / 空字符串字段会被跳过 */
function buildQuery(params) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params || {})) {
    if (value === undefined || value === null || value === "") continue;
    search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

// —— 工作区 CRUD ——

/** GET /api/workspaces → 工作区列表（含 is_default、会话数、文件/字节用量） */
export function listWorkspaces() {
  return request("/api/workspaces");
}

/** POST /api/workspaces {"name"} → 新建的工作区 */
export function createWorkspace(name) {
  return request("/api/workspaces", { method: "POST", body: { name } });
}

/** PATCH /api/workspaces/{id} {"name"} → 重命名后的工作区 */
export function renameWorkspace(id, name) {
  return request(`/api/workspaces/${enc(id)}`, {
    method: "PATCH",
    body: { name },
  });
}

/**
 * DELETE /api/workspaces/{id}
 * confirm_name 同时放在请求体与 query（design.md D4：体或参数均可）；
 * 默认工作区后端返回 409。
 */
export function deleteWorkspace(id, confirmName) {
  return request(
    `/api/workspaces/${enc(id)}${buildQuery({ confirm_name: confirmName })}`,
    {
      method: "DELETE",
      body: { confirm_name: confirmName },
    }
  );
}

// —— 会话归属 ——

/** GET /api/workspaces/{id}/sessions?limit=&offset= → 按 updated_at desc 的会话列表 */
export function listWorkspaceSessions(id, { limit = 100, offset = 0 } = {}) {
  return request(
    `/api/workspaces/${enc(id)}/sessions${buildQuery({ limit, offset })}`
  );
}

/** PATCH /api/agents/{agent}/chat/{sid}/workspace {"workspace_id": "..."} */
export function moveSessionToWorkspace(agent, sessionId, workspaceId) {
  return request(
    `/api/agents/${enc(agent)}/chat/${enc(sessionId)}/workspace`,
    { method: "PATCH", body: { workspace_id: workspaceId } }
  );
}

/**
 * GET /api/agents/{agent}/chat/{sid}
 * → {session_id, agent, workspace_id, title, created_at, updated_at}
 * 用于从旧 localStorage / 分享链接恢复时定位工作区。
 */
export function getSessionMeta(agent, sessionId) {
  return request(`/api/agents/${enc(agent)}/chat/${enc(sessionId)}`);
}

// —— 工作区文件 ——

/** 读取可选的 session 作用域（粘贴附件位于 pasted/<session_id>/）。 */
function sessionIdOf(options) {
  if (!options) return "";
  if (typeof options === "string") return options;
  return typeof options.sessionId === "string" ? options.sessionId : "";
}

/**
 * GET /api/workspaces/{id}/files?path=&session_id= → {entries, truncated, usage}
 * 访问 `pasted/` 路径时必须带 `sessionId`；普通列表不传。
 */
export function listWorkspaceFiles(id, path = "", options = {}) {
  return request(
    `/api/workspaces/${enc(id)}/files${buildQuery({
      path,
      session_id: sessionIdOf(options),
    })}`
  );
}

/**
 * POST /api/workspaces/{id}/files?path=&session_id= （multipart，多文件）
 * 字段名使用 `files`（与知识库多文件上传保持一致）。
 * 上传到 `pasted/<session_id>/` 时必须带 `sessionId`。
 */
export function uploadWorkspaceFiles(id, path, files, options = {}) {
  const form = new FormData();
  for (const file of files) form.append("files", file);
  return requestForm(
    `/api/workspaces/${enc(id)}/files${buildQuery({
      path,
      session_id: sessionIdOf(options),
    })}`,
    form
  );
}

/** GET /api/workspaces/{id}/files/content?path=&session_id= → {blob, filename} */
export function downloadWorkspaceFile(id, path, options = {}) {
  return requestBlob(
    `/api/workspaces/${enc(id)}/files/content${buildQuery({
      path,
      session_id: sessionIdOf(options),
    })}`
  );
}

/** DELETE /api/workspaces/{id}/files?path=&recursive=&session_id= */
export function deleteWorkspaceFile(id, path, recursive = false, options = {}) {
  return request(
    `/api/workspaces/${enc(id)}/files${buildQuery({
      path,
      recursive: recursive ? "true" : "",
      session_id: sessionIdOf(options),
    })}`,
    { method: "DELETE" }
  );
}
