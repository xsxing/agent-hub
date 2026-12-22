// 知识库未答问题的「有答案时提醒我」关注 API
import { request } from "../api";

function sessionPath(agent, sessionId) {
  return `/api/agents/${encodeURIComponent(agent)}/chat/${encodeURIComponent(sessionId)}`;
}

function watchPath(agent, sessionId, messageId) {
  return `${sessionPath(agent, sessionId)}/messages/${encodeURIComponent(messageId)}/answer-watches`;
}

/** GET .../answer-watches → [{id, message_id, kb_id, kb_name, question, status, evidence}] */
export function listAnswerWatches(agent, sessionId) {
  return request(`${sessionPath(agent, sessionId)}/answer-watches`);
}

/** PUT .../messages/<message_id>/answer-watches body {question, kb_id} */
export function putAnswerWatch(agent, sessionId, messageId, question, kbId) {
  return request(watchPath(agent, sessionId, messageId), {
    method: "PUT",
    body: { question, kb_id: kbId },
  });
}

/** DELETE .../messages/<message_id>/answer-watches（幂等） */
export function deleteAnswerWatch(agent, sessionId, messageId) {
  return request(watchPath(agent, sessionId, messageId), { method: "DELETE" });
}
