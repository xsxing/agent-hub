// 提示词版本、发布、回滚与 A/B 实验管理 API（仅管理员；Agent Runtime）
import { request } from "../api";

function agentBase(agent) {
  return `/api/admin/prompts/${encodeURIComponent(agent)}`;
}

/** GET /api/admin/prompts → {agents:[{agent_name,title,description,preset_system_prompt,versions_count,published_version,active_experiment}]} */
export function getPromptOverview() {
  return request("/api/admin/prompts");
}

/** GET /api/admin/prompts/<agent>/versions → [{id,version,system_prompt,status,label,notes,...}] */
export function listPromptVersions(agent) {
  return request(`${agentBase(agent)}/versions`);
}

/** POST /api/admin/prompts/<agent>/versions → 新草稿版本
 *  payload: {system_prompt?, from_preset?, notes?, label?} */
export function createPromptVersion(agent, payload) {
  return request(`${agentBase(agent)}/versions`, { method: "POST", body: payload });
}

/** PATCH /api/admin/prompts/<agent>/versions/<version> → 更新草稿 */
export function updatePromptVersion(agent, version, payload) {
  return request(`${agentBase(agent)}/versions/${encodeURIComponent(version)}`, {
    method: "PATCH",
    body: payload,
  });
}

/** DELETE /api/admin/prompts/<agent>/versions/<version> → 删除草稿 */
export function deletePromptVersion(agent, version) {
  return request(`${agentBase(agent)}/versions/${encodeURIComponent(version)}`, {
    method: "DELETE",
  });
}

/** POST /api/admin/prompts/<agent>/versions/<version>/publish */
export function publishPromptVersion(agent, version) {
  return request(
    `${agentBase(agent)}/versions/${encodeURIComponent(version)}/publish`,
    { method: "POST" },
  );
}

/** POST /api/admin/prompts/<agent>/versions/<version>/rollback（重新发布历史版本） */
export function rollbackPromptVersion(agent, version) {
  return request(
    `${agentBase(agent)}/versions/${encodeURIComponent(version)}/rollback`,
    { method: "POST" },
  );
}

/** GET /api/admin/prompts/<agent>/experiments */
export function listPromptExperiments(agent) {
  return request(`${agentBase(agent)}/experiments`);
}

/** POST /api/admin/prompts/<agent>/experiments → 新草稿实验
 *  payload: {name, variant_a_version_id, variant_b_version_id, traffic_b_percent} */
export function createPromptExperiment(agent, payload) {
  return request(`${agentBase(agent)}/experiments`, { method: "POST", body: payload });
}

/** PATCH /api/admin/prompts/<agent>/experiments/<id> */
export function updatePromptExperiment(agent, experimentId, payload) {
  return request(`${agentBase(agent)}/experiments/${encodeURIComponent(experimentId)}`, {
    method: "PATCH",
    body: payload,
  });
}

/** DELETE /api/admin/prompts/<agent>/experiments/<id> */
export function deletePromptExperiment(agent, experimentId) {
  return request(`${agentBase(agent)}/experiments/${encodeURIComponent(experimentId)}`, {
    method: "DELETE",
  });
}

/** POST /api/admin/prompts/<agent>/experiments/<id>/start */
export function startPromptExperiment(agent, experimentId) {
  return request(
    `${agentBase(agent)}/experiments/${encodeURIComponent(experimentId)}/start`,
    { method: "POST" },
  );
}

/** POST /api/admin/prompts/<agent>/experiments/<id>/stop */
export function stopPromptExperiment(agent, experimentId) {
  return request(
    `${agentBase(agent)}/experiments/${encodeURIComponent(experimentId)}/stop`,
    { method: "POST" },
  );
}
