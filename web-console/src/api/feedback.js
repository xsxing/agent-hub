// 消息反馈 API：PUT/DELETE /api/agents/<name>/chat/<sid>/messages/<mid>/feedback
import { request } from "../api";

function feedbackPath(agent, sessionId, messageId) {
  return `/api/agents/${encodeURIComponent(agent)}/chat/${encodeURIComponent(
    sessionId
  )}/messages/${encodeURIComponent(messageId)}/feedback`;
}

/**
 * 提交或修改当前用户对某条 assistant 消息的反馈。
 * @param {string} agent
 * @param {string} sessionId
 * @param {number|string} messageId
 * @param {"up"|"down"} rating
 * @param {string|null} [comment]
 */
export function setMessageFeedback(agent, sessionId, messageId, rating, comment = null) {
  const trimmed = typeof comment === "string" ? comment.trim() : "";
  return request(feedbackPath(agent, sessionId, messageId), {
    method: "PUT",
    body: { rating, comment: trimmed || null },
  });
}

/** 撤回当前用户对某条 assistant 消息的反馈（幂等）。 */
export function deleteMessageFeedback(agent, sessionId, messageId) {
  return request(feedbackPath(agent, sessionId, messageId), { method: "DELETE" });
}
