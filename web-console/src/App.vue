<script setup>
// 根组件：全局顶栏（产品名、/chat /resume 导航、当前用户名、登出）。
// 登录页不显示顶栏。登出走 auth.logout()（已清两个会话 key），
// 本地再清一次页面内存状态由各页面的 onUnmounted/守卫兜底——
// 这里直接重置 conversation 相关 localStorage（与 store 同源的 clearConversationKeys），
// 然后由路由守卫把人送去 /login。
import { computed, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useAuthStore, clearConversationKeys } from "./stores/auth";

const route = useRoute();
const router = useRouter();
const auth = useAuthStore();

const showBar = computed(() => route.path !== "/login");
const username = computed(() => (auth.user && auth.user.username) || "");
const isAdmin = computed(() => (auth.user && auth.user.role) === "admin");
const userInitial = computed(() =>
  username.value ? username.value.slice(0, 1).toUpperCase() : "?"
);
const loggingOut = ref(false);

async function onLogout() {
  if (loggingOut.value) return;
  loggingOut.value = true;
  try {
    await auth.logout(); // 已清除 hub_server_auth + 两个会话 key
    clearConversationKeys(); // 双保险（幂等）：确保会话 key 不残留
    router.push("/login");
  } finally {
    loggingOut.value = false;
  }
}
</script>

<template>
  <div class="app-shell">
    <header v-if="showBar" class="top-bar">
      <div class="brand">
        <span class="brand-mark" aria-hidden="true">✦</span>
        <span class="brand-text">Agent Hub</span>
      </div>
      <nav class="nav">
        <router-link to="/chat" class="nav-link" :class="{ active: route.path === '/chat' }">
          聊天
        </router-link>
        <router-link to="/resume" class="nav-link" :class="{ active: route.path === '/resume' }">
          简历工作台
        </router-link>
        <router-link to="/agents" class="nav-link" :class="{ active: route.path.startsWith('/agents') }">
          助手
        </router-link>
        <router-link to="/skills" class="nav-link" :class="{ active: route.path === '/skills' }">
          技能
        </router-link>
        <router-link to="/knowledge" class="nav-link" :class="{ active: route.path.startsWith('/knowledge') }">
          知识库
        </router-link>
        <router-link to="/memories" class="nav-link" :class="{ active: route.path === '/memories' }">
          记忆
        </router-link>
        <router-link v-if="isAdmin" to="/settings" class="nav-link" :class="{ active: route.path === '/settings' }">
          设置
        </router-link>
        <router-link v-if="isAdmin" to="/users" class="nav-link" :class="{ active: route.path === '/users' }">
          用户
        </router-link>
      </nav>
      <div class="user-area">
        <span v-if="username" class="avatar" aria-hidden="true">{{ userInitial }}</span>
        <div v-if="username" class="user-meta">
          <span class="username">{{ username }}</span>
          <span v-if="isAdmin" class="role">管理员</span>
        </div>
        <button type="button" class="btn btn-ghost btn-logout" :disabled="loggingOut" @click="onLogout">
          {{ loggingOut ? "退出中…" : "退出" }}
        </button>
      </div>
    </header>
    <router-view />
  </div>
</template>

<style scoped>
.app-shell {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
}

.top-bar {
  position: sticky;
  top: 0;
  z-index: 50;
  display: flex;
  align-items: center;
  gap: 22px;
  height: var(--topbar-h);
  padding: 0 22px;
  background: rgba(255, 255, 255, 0.82);
  backdrop-filter: blur(16px) saturate(1.2);
  border-bottom: 1px solid rgba(229, 232, 240, 0.9);
  box-shadow: 0 1px 0 rgba(15, 23, 42, 0.02);
  flex-shrink: 0;
}

.brand {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-shrink: 0;
}

.brand-mark {
  display: grid;
  place-items: center;
  width: 32px;
  height: 32px;
  border-radius: 10px;
  color: #fff;
  font-size: 16px;
  line-height: 1;
  background: linear-gradient(
    135deg,
    #5b8cff 0%,
    var(--brand-500) 55%,
    var(--brand-700) 100%
  );
  box-shadow: 0 6px 14px rgba(51, 112, 255, 0.28);
}

.brand-text {
  font-size: 16px;
  font-weight: 700;
  letter-spacing: -0.02em;
  color: var(--text);
}

.nav {
  display: flex;
  gap: 4px;
  flex: 1;
  min-width: 0;
  overflow-x: auto;
  scrollbar-width: none;
}

.nav::-webkit-scrollbar {
  display: none;
}

.nav-link {
  padding: 8px 12px;
  border-radius: 9px;
  font-size: 13.5px;
  color: var(--text-secondary);
  white-space: nowrap;
  transition:
    background-color 0.18s ease,
    color 0.18s ease,
    box-shadow 0.18s ease;
}

.nav-link:hover {
  color: var(--brand-600);
  background: var(--brand-50);
}

.nav-link.active {
  color: var(--brand-600);
  background: var(--brand-50);
  font-weight: 600;
  box-shadow: inset 0 0 0 1px var(--brand-100);
}

.user-area {
  display: flex;
  align-items: center;
  gap: 9px;
  min-width: 0;
}

.avatar {
  display: grid;
  place-items: center;
  width: 30px;
  height: 30px;
  flex-shrink: 0;
  border-radius: 50%;
  border: 1px solid var(--brand-100);
  background: linear-gradient(135deg, #eef4ff, #dbe8ff);
  color: var(--brand-600);
  font-size: 12.5px;
  font-weight: 700;
}

.user-meta {
  display: flex;
  flex-direction: column;
  min-width: 0;
  line-height: 1.2;
}

.username {
  max-width: 140px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text);
  font-size: 12.5px;
  font-weight: 600;
}

.role {
  color: var(--text-muted);
  font-size: 10.5px;
}

.btn-logout {
  min-height: 32px;
  padding: 0 12px;
  border-radius: 9px;
  font-size: 12.5px;
}

@media (max-width: 760px) {
  .top-bar {
    gap: 12px;
    padding: 0 14px;
  }

  .brand-text,
  .user-meta {
    display: none;
  }
}
</style>
