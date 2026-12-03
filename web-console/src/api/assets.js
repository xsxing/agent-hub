// 可信图片资产 API（/api/assets）。上传与签名需要 Bearer，由 request/requestForm
// 统一处理令牌、401 刷新与错误信封。
import { request, requestForm } from "../api";

/**
 * POST /api/assets（multipart，字段名 `file`）
 * @param {File|Blob} file
 * @returns {Promise<{id: string, mime: string, size: number, created_at?: string}>}
 */
export function uploadAsset(file) {
  const formData = new FormData();
  formData.append("file", file);
  return requestForm("/api/assets", formData);
}

/**
 * DELETE /api/assets/<id>
 * @param {string} id
 * @returns {Promise<{deleted: boolean}>}
 */
export function deleteAsset(id) {
  return request(`/api/assets/${encodeURIComponent(id)}`, { method: "DELETE" });
}

/**
 * POST /api/assets/sign
 * 批量签发可信引用（asset:// / workspace:）。
 * @param {string|undefined} workspaceId workspace: 引用必填
 * @param {string[]} refs
 * @returns {Promise<{items: Array<{ref: string, url?: string, expires_at?: string, error?: string}>}>}
 */
export function signAssetRefs(workspaceId, refs) {
  return request("/api/assets/sign", {
    method: "POST",
    body: { workspace_id: workspaceId || undefined, refs },
  });
}
