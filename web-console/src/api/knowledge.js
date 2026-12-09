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

/**
 * POST /api/knowledge/search → { query, chunks: [...], retrieval: {...} }
 * `chunks` 按最终排序分降序，每个片段带 `score`（0-1），并可能带可空的
 * `vector_score` / `lexical_score` / `rerank_score`；
 * `retrieval` 为 `{mode, rerank, score_kind, exhaustive, candidates}`。
 * `candidate_limit` 为每腿候选数（1-100，默认 20）。
 */
export function searchKnowledge({ kbIds, query, topK = 5, candidateLimit = 20 } = {}) {
  return request("/api/knowledge/search", {
    method: "POST",
    body: {
      kb_ids: kbIds,
      query,
      top_k: topK,
      candidate_limit: candidateLimit,
    },
  });
}

export function getKnowledgeStatus() {
  return request("/api/knowledge/status");
}

/** POST /api/knowledge/bases/<id>/documents/jobs（多文件，返回 202 jobs/skipped） */
export function uploadKbDocuments(kbId, files) {
  const form = new FormData();
  for (const file of files) form.append("files", file);
  return requestForm(
    `/api/knowledge/bases/${encodeURIComponent(kbId)}/documents/jobs`,
    form
  );
}

/** GET /api/knowledge/jobs?status=&kb_id=&q=&limit=&offset= */
export function listKbJobs({ status, kbId, q, limit = 20, offset = 0 } = {}) {
  const params = new URLSearchParams();
  if (status) params.set("status", status);
  if (kbId) params.set("kb_id", kbId);
  if (q) params.set("q", q);
  params.set("limit", String(limit));
  params.set("offset", String(offset));
  return request(`/api/knowledge/jobs?${params.toString()}`);
}

export function retryKbJob(id) {
  return request(`/api/knowledge/jobs/${encodeURIComponent(id)}/retry`, {
    method: "POST",
  });
}

export function cancelKbJob(id) {
  return request(`/api/knowledge/jobs/${encodeURIComponent(id)}/cancel`, {
    method: "POST",
  });
}
