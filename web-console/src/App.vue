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
      <span class="brand">Agent Hub</span>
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
        <span v-if="username" class="username">{{ username }}</span>
        <button type="button" class="btn btn-secondary btn-logout" :disabled="loggingOut" @click="onLogout">
          {{ loggingOut ? "登出中…" : "登出" }}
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
  display: flex;
  align-items: center;
  gap: 20px;
  height: 48px;
  padding: 0 16px;
  background: #fff;
  border-bottom: 1px solid #e5e7eb;
  flex-shrink: 0;
}

.brand {
  font-weight: 700;
  font-size: 15px;
  color: #1f2329;
}

.nav {
  display: flex;
  gap: 4px;
  flex: 1;
  min-width: 0;
}

.nav-link {
  padding: 5px 12px;
  border-radius: 6px;
  font-size: 14px;
  color: #5b6472;
  transition:
    background-color 0.15s ease,
    color 0.15s ease;
}

.nav-link:hover {
  color: #3370ff;
  background: #f0f5ff;
}

.nav-link.active {
  color: #3370ff;
  background: #f0f5ff;
  font-weight: 500;
}

.user-area {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.username {
  font-size: 13px;
  color: #5b6472;
  max-width: 160px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.btn-logout {
  padding: 4px 12px;
  font-size: 13px;
}

/* 手机宽度 */
@media (max-width: 640px) {
  .top-bar {
    gap: 10px;
    padding: 0 12px;
  }

  .username {
    display: none;
  }
}
</style>
