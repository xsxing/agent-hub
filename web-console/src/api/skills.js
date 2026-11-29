// 技能 API：列表、上传、详情、文件、发布/复制
import { request, requestForm } from "../api";

/** GET /api/skills → [{id,name,title,description,visibility,status,owned,...}] */
export function listSkills() {
  return request("/api/skills");
}

/** POST /api/skills（multipart） */
export function uploadSkill(file, { visibility = "private", replace = false } = {}) {
  const form = new FormData();
  form.append("file", file);
  form.append("visibility", visibility);
  if (replace) form.append("replace", "1");
  return requestForm("/api/skills", form);
}

/** GET /api/skills/<id> → 详情（含 body 与 files 清单） */
export function getSkill(id) {
  return request(`/api/skills/${encodeURIComponent(id)}`);
}

/** GET /api/skills/<id>/files/<path> → {path, content, size} */
export function getSkillFile(id, path) {
  const encodedPath = String(path)
    .split("/")
    .map(encodeURIComponent)
    .join("/");
  return request(
    `/api/skills/${encodeURIComponent(id)}/files/${encodedPath}`
  );
}

/** PATCH /api/skills/<id> */
export function updateSkill(id, body) {
  return request(`/api/skills/${encodeURIComponent(id)}`, {
    method: "PATCH",
    body,
  });
}

/** DELETE /api/skills/<id> */
export function deleteSkill(id) {
  return request(`/api/skills/${encodeURIComponent(id)}`, { method: "DELETE" });
}

/** POST /api/skills/<id>/publish（管理员） */
export function publishSkill(id) {
  return request(`/api/skills/${encodeURIComponent(id)}/publish`, {
    method: "POST",
  });
}

/** POST /api/skills/<id>/fork（复制共享技能到我的） */
export function forkSkill(id) {
  return request(`/api/skills/${encodeURIComponent(id)}/fork`, {
    method: "POST",
  });
}
