// 管理员 API：用户管理（路径相对同源，dev 走 vite 代理，部署走 nginx）
import { request } from "../api";

/** GET /api/admin/users → [{id, username, role, created_at}] */
export function listUsers() {
  return request("/api/admin/users");
}

/** PATCH /api/admin/users/<id>/role → 用户信息 */
export function changeUserRole(id, role) {
  return request(`/api/admin/users/${id}/role`, { method: "PATCH", body: { role } });
}

/** DELETE /api/admin/users/<id> → {deleted} */
export function deleteUser(id) {
  return request(`/api/admin/users/${id}`, { method: "DELETE" });
}
