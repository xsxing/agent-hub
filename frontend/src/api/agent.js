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
