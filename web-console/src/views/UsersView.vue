<script setup>
// 用户管理（管理员）：列表 + 角色切换 + 删除（confirm）。非管理员进入即提示并返回。
import { onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { useAuthStore } from "../stores/auth";
import { listUsers, changeUserRole, deleteUser } from "../api/admin";
import { ApiError } from "../api";

const router = useRouter();
const auth = useAuthStore();
const users = ref([]);
const loading = ref(true);
const errorMessage = ref("");
const busyId = ref(0);

async function refresh() {
  loading.value = true;
  errorMessage.value = "";
  try {
    users.value = await listUsers();
  } catch (error) {
    errorMessage.value = error instanceof ApiError ? error.message : "加载用户失败";
  } finally {
    loading.value = false;
  }
}

async function onRoleChange(user, event) {
  const role = event.target.value;
  busyId.value = user.id;
  try {
    const updated = await changeUserRole(user.id, role);
    users.value = users.value.map((u) => (u.id === user.id ? updated : u));
  } catch (error) {
    errorMessage.value = error instanceof ApiError ? error.message : "修改角色失败";
    await refresh(); // 回显真实角色
  } finally {
    busyId.value = 0;
  }
}

async function onDelete(user) {
  // 简历/令牌在Hub Server库内级联删除；跨库的聊天会话立即不可访问（数据保留在 agent 库，
  // 见 design.md 的已知限制），提示文案不夸大删除范围。
  if (!window.confirm(`确定删除用户「${user.username}」？其简历与登录令牌将删除，聊天会话将立即不可访问。`)) return;
  busyId.value = user.id;
  try {
    await deleteUser(user.id);
    users.value = users.value.filter((u) => u.id !== user.id);
  } catch (error) {
    errorMessage.value = error instanceof ApiError ? error.message : "删除失败";
  } finally {
    busyId.value = 0;
  }
}

onMounted(async () => {
  if (auth.user && auth.user.role !== "admin") {
    router.replace("/agents/chat");
    return;
  }
  await refresh();
});
</script>

<template>
  <main class="users-page">
    <h2>用户管理</h2>
    <div v-if="errorMessage" class="error-bar" role="alert">{{ errorMessage }}</div>
    <div v-if="loading" class="hint">加载中…</div>
    <table v-else class="user-table">
      <thead>
        <tr><th>ID</th><th>用户名</th><th>角色</th><th>创建时间</th><th>操作</th></tr>
      </thead>
      <tbody>
        <tr v-for="u in users" :key="u.id">
          <td>{{ u.id }}</td>
          <td>{{ u.username }}</td>
          <td>
            <select
              :value="u.role"
              :disabled="busyId === u.id || u.id === auth.user?.id"
              :title="u.id === auth.user?.id ? '不能修改自己的角色' : ''"
              @change="onRoleChange(u, $event)"
            >
              <option value="user">user</option>
              <option value="admin">admin</option>
            </select>
          </td>
          <td>{{ (u.created_at || "").slice(0, 19).replace("T", " ") }}</td>
          <td>
            <button
              type="button"
              class="btn btn-secondary btn-danger"
              :disabled="busyId === u.id || u.id === auth.user?.id"
              :title="u.id === auth.user?.id ? '不能删除自己' : ''"
              @click="onDelete(u)"
            >
              删除
            </button>
          </td>
        </tr>
      </tbody>
    </table>
  </main>
</template>

<style scoped>
.users-page {
  max-width: 760px;
  margin: 0 auto;
  padding: 24px 16px;
}
.user-table {
  width: 100%;
  border-collapse: collapse;
  margin-top: 12px;
}
.user-table th,
.user-table td {
  padding: 8px 10px;
  border-bottom: 1px solid var(--border, #e5e7eb);
  text-align: left;
  font-size: 14px;
}
.btn-danger {
  color: #b91c1c;
}
.hint {
  padding: 16px 0;
  color: #6b7280;
}
.error-bar {
  margin: 12px 0;
  padding: 8px 12px;
  border-radius: 6px;
  background: #fef2f2;
  color: #b91c1c;
}
</style>
