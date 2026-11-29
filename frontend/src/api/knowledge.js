// 知识库 API：知识库 CRUD、文档上传/删除、共享发布、embedding 状态
import { request, requestForm } from "../api";

export function listKnowledgeBases() {
  return request("/api/knowledge/bases");
}

export function createKnowledgeBase({ name, description = "", visibility = "private" }) {
  return request("/api/knowledge/bases", {
    method: "POST",
    body: { name, description, visibility },
  });
}

export function getKnowledgeBase(id) {
  return request(`/api/knowledge/bases/${encodeURIComponent(id)}`);
}

export function updateKnowledgeBase(id, body) {
  return request(`/api/knowledge/bases/${encodeURIComponent(id)}`, {
    method: "PATCH",
    body,
  });
}

export function deleteKnowledgeBase(id) {
  return request(`/api/knowledge/bases/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
}

export function publishKnowledgeBase(id) {
  return request(`/api/knowledge/bases/${encodeURIComponent(id)}/publish`, {
    method: "POST",
  });
}

export function uploadKbDocument(kbId, file) {
  const form = new FormData();
  form.append("file", file);
  return requestForm(
    `/api/knowledge/bases/${encodeURIComponent(kbId)}/documents`,
    form
  );
}

export function deleteKbDocument(kbId, documentId) {
  return request(
    `/api/knowledge/bases/${encodeURIComponent(kbId)}/documents/${encodeURIComponent(documentId)}`,
    { method: "DELETE" }
  );
}

export function getKnowledgeStatus() {
  return request("/api/knowledge/status");
}
