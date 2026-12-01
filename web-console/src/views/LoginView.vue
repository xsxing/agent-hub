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

const redirectTarget = typeof route.query.redirect === "string" ? route.query.redirect : "/agents/chat";

function goAfterLogin() {
  // 只允许站内路径，避免开放重定向
  const target = redirectTarget.startsWith("/") && !redirectTarget.startsWith("//")
    ? redirectTarget
    : "/agents/chat";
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
      <div class="login-mark" aria-hidden="true">✦</div>
      <h1>Agent Hub</h1>
      <p class="subtitle">登录后使用聊天、简历与工作区</p>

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

/* ---------- 视觉刷新 ---------- */
.login-page {
  position: relative;
  overflow: hidden;
  background:
    radial-gradient(
      720px 420px at 12% 8%,
      rgba(219, 232, 255, 0.85) 0%,
      rgba(219, 232, 255, 0) 60%
    ),
    radial-gradient(
      680px 400px at 92% 18%,
      rgba(232, 235, 255, 0.9) 0%,
      rgba(232, 235, 255, 0) 58%
    ),
    var(--bg);
}

.login-page::before,
.login-page::after {
  content: "";
  position: absolute;
  border-radius: 50%;
  filter: blur(8px);
  pointer-events: none;
}

.login-page::before {
  top: -120px;
  left: -80px;
  width: 340px;
  height: 340px;
  background: radial-gradient(circle, rgba(51, 112, 255, 0.14), transparent 68%);
}

.login-page::after {
  right: -100px;
  bottom: -140px;
  width: 380px;
  height: 380px;
  background: radial-gradient(circle, rgba(124, 92, 255, 0.12), transparent 68%);
}

.login-card {
  position: relative;
  z-index: 1;
  max-width: 400px;
  padding: 38px 32px 32px;
  border: 1px solid rgba(255, 255, 255, 0.72);
  border-radius: 22px;
  background: rgba(255, 255, 255, 0.92);
  box-shadow: var(--shadow-lg);
  backdrop-filter: blur(18px);
}

.login-mark {
  display: grid;
  place-items: center;
  width: 46px;
  height: 46px;
  margin: 0 auto 14px;
  border-radius: 14px;
  background: linear-gradient(
    135deg,
    #5b8cff 0%,
    var(--brand-500) 55%,
    var(--brand-700) 100%
  );
  color: #fff;
  font-size: 22px;
  box-shadow: 0 10px 22px rgba(51, 112, 255, 0.3);
}

h1 {
  font-size: 22px;
  font-weight: 700;
  letter-spacing: -0.02em;
}

.subtitle {
  margin: 6px 0 22px;
  font-size: 13px;
  color: var(--text-muted);
}

.error-bar {
  border-radius: 10px;
}

.field {
  margin-bottom: 16px;
}

.field-label {
  margin-bottom: 6px;
  color: var(--text-secondary);
  font-size: 12.5px;
  font-weight: 600;
}

.field input {
  height: 44px;
  padding: 0 12px;
  border-color: var(--border);
  border-radius: 11px;
  background: var(--surface);
  box-shadow: var(--shadow-xs);
}

.field input:focus {
  border-color: var(--brand-500);
  box-shadow: 0 0 0 3px var(--brand-100);
}

.actions {
  gap: 10px;
  margin-top: 22px;
}

.actions .btn {
  min-height: 44px;
  border-radius: 11px;
}

.actions .btn:first-child {
  flex: 1.3;
}
</style>
