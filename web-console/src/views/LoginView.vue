<script setup>
import { ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useAuthStore } from "../stores/auth";
import { ApiError } from "../api";

const route = useRoute();
const router = useRouter();
const auth = useAuthStore();

const username = ref("");
const password = ref("");
const errorMessage = ref("");
const busy = ref(false);

const redirectTarget = typeof route.query.redirect === "string" ? route.query.redirect : "/chat";

function goAfterLogin() {
  // 只允许站内路径，避免开放重定向
  const target = redirectTarget.startsWith("/") && !redirectTarget.startsWith("//")
    ? redirectTarget
    : "/chat";
  router.push(target);
}

async function submit(mode) {
  if (busy.value) return;
  errorMessage.value = "";
  const name = username.value.trim();
  const pwd = password.value;
  if (!name || !pwd) {
    errorMessage.value = "请输入用户名和密码";
    return;
  }
  busy.value = true;
  try {
    if (mode === "login") {
      await auth.login(name, pwd);
      goAfterLogin();
    } else {
      await auth.register(name, pwd);
      // 注册成功后自动用同一组凭据登录，省一次输入
      await auth.login(name, pwd);
      goAfterLogin();
    }
  } catch (error) {
    errorMessage.value = error instanceof ApiError ? error.message : "操作失败，请稍后重试";
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <main class="login-page">
    <form class="login-card" @submit.prevent="submit('login')">
      <h1>Agent Hub 登录</h1>
      <p class="subtitle">登录后使用聊天与简历工作台</p>

      <div v-if="errorMessage" class="error-bar" role="alert">{{ errorMessage }}</div>

      <label class="field">
        <span class="field-label">用户名</span>
        <input
          v-model="username"
          type="text"
          name="username"
          autocomplete="username"
          placeholder="3-32 位字母、数字或 . _ -"
          :disabled="busy"
        />
      </label>

      <label class="field">
        <span class="field-label">密码</span>
        <input
          v-model="password"
          type="password"
          name="password"
          autocomplete="current-password"
          placeholder="至少 8 位"
          :disabled="busy"
        />
      </label>

      <div class="actions">
        <button type="submit" class="btn btn-primary" :disabled="busy">
          {{ busy ? "处理中…" : "登录" }}
        </button>
        <button
          type="button"
          class="btn btn-secondary"
          :disabled="busy"
          @click="submit('register')"
        >
          注册
        </button>
      </div>
    </form>
  </main>
</template>

<style scoped>
.login-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px 16px;
}

.login-card {
  width: 100%;
  max-width: 380px;
  background: #fff;
  border: 1px solid #e5e7eb;
  border-radius: 10px;
  padding: 32px 28px;
  box-shadow: 0 4px 16px rgba(31, 35, 41, 0.06);
}

h1 {
  font-size: 20px;
  font-weight: 600;
  text-align: center;
}

.subtitle {
  margin: 6px 0 20px;
  font-size: 13px;
  color: #6b7280;
  text-align: center;
}

.error-bar {
  margin-bottom: 16px;
  padding: 9px 12px;
  border: 1px solid #f5c2c7;
  border-radius: 6px;
  background: #fdf0f1;
  color: #b42318;
  font-size: 13px;
}

.field {
  display: block;
  margin-bottom: 14px;
}

.field-label {
  display: block;
  margin-bottom: 5px;
  font-size: 13px;
  color: #4b5563;
}

.field input {
  width: 100%;
  padding: 9px 11px;
  border: 1px solid #d0d3d9;
  border-radius: 6px;
  background: #fff;
  color: inherit;
  outline: none;
  transition: border-color 0.15s ease;
}

.field input:focus {
  border-color: #3370ff;
}

.field input:disabled {
  background: #f5f6f8;
}

.actions {
  display: flex;
  gap: 10px;
  margin-top: 20px;
}

.actions .btn {
  flex: 1;
}
</style>
