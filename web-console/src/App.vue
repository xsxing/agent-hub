<script setup>
// 根组件：全局顶栏（产品名、/chat /resume 导航、当前用户名、登出）。
// 登录页不显示顶栏。登出走 auth.logout()（已清两个会话 key），
// 本地再清一次页面内存状态由各页面的 onUnmounted/守卫兜底——
// 这里直接重置 conversation 相关 localStorage（与 store 同源的 clearConversationKeys），
// 然后由路由守卫把人送去 /login。
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useAuthStore, clearConversationKeys } from "./stores/auth";

const route = useRoute();
const router = useRouter();
const auth = useAuthStore();

// 登录页与公开分享页不渲染登录态顶栏（分享页自带只读页头）。
const showBar = computed(
  () => route.path !== "/login" && route.meta?.public !== true
);
const username = computed(() => (auth.user && auth.user.username) || "");
const isAdmin = computed(() => (auth.user && auth.user.role) === "admin");
const userInitial = computed(() =>
  username.value ? username.value.slice(0, 1).toUpperCase() : "?"
);
const loggingOut = ref(false);
const menuOpen = ref(false);
const userMenuRef = ref(null);

function toggleMenu() {
  menuOpen.value = !menuOpen.value;
}

function closeMenu() {
  menuOpen.value = false;
}

function onDocumentClick(event) {
  if (!menuOpen.value) return;
  if (userMenuRef.value && userMenuRef.value.contains(event.target)) return;
  closeMenu();
}

function onDocumentKeydown(event) {
  if (event.key === "Escape") closeMenu();
}

onMounted(() => {
  document.addEventListener("click", onDocumentClick);
  document.addEventListener("keydown", onDocumentKeydown);
});

onBeforeUnmount(() => {
  document.removeEventListener("click", onDocumentClick);
  document.removeEventListener("keydown", onDocumentKeydown);
});

watch(
  () => route.path,
  () => closeMenu()
);

async function onLogout() {
  if (loggingOut.value) return;
  closeMenu();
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
        <router-link
          to="/agents/chat"
          class="nav-link"
          :class="{ active: route.path.startsWith('/agents') || route.path === '/chat' }"
        >
          对话
        </router-link>
        <router-link to="/resume" class="nav-link" :class="{ active: route.path === '/resume' }">
          简历工作台
        </router-link>
        <router-link to="/skills" class="nav-link" :class="{ active: route.path === '/skills' }">
          技能
        </router-link>
        <router-link to="/knowledge" class="nav-link" :class="{ active: route.path.startsWith('/knowledge') }">
          知识库
        </router-link>
      </nav>
      <div ref="userMenuRef" class="user-area">
        <button
          type="button"
          class="user-button"
          aria-haspopup="menu"
          :aria-expanded="menuOpen"
          @click="toggleMenu"
        >
          <span v-if="username" class="avatar" aria-hidden="true">{{ userInitial }}</span>
          <span v-if="username" class="user-meta">
            <span class="username">{{ username }}</span>
            <span v-if="isAdmin" class="role">管理员</span>
          </span>
          <span class="chevron" :class="{ open: menuOpen }" aria-hidden="true">⌄</span>
        </button>

        <transition name="menu-pop">
          <div v-if="menuOpen" class="user-menu" role="menu" aria-label="用户菜单">
            <div class="user-menu-head">
              <span class="avatar avatar-lg" aria-hidden="true">{{ userInitial }}</span>
              <div class="user-menu-identity">
                <p class="user-menu-name">{{ username }}</p>
                <p class="user-menu-role">{{ isAdmin ? "管理员" : "普通用户" }}</p>
              </div>
            </div>
            <div class="user-menu-sep"></div>
            <router-link
              to="/memories"
              class="user-menu-item"
              :class="{ active: route.path === '/memories' }"
              role="menuitem"
              @click="closeMenu"
            >
              <span class="menu-icon" aria-hidden="true">◇</span>
              <span>记忆</span>
            </router-link>
            <template v-if="isAdmin">
              <router-link
                to="/settings"
                class="user-menu-item"
                :class="{ active: route.path === '/settings' }"
                role="menuitem"
                @click="closeMenu"
              >
                <span class="menu-icon" aria-hidden="true">⚙</span>
                <span>模型配置</span>
              </router-link>
              <router-link
                to="/prompts"
                class="user-menu-item"
                :class="{ active: route.path === '/prompts' }"
                role="menuitem"
                @click="closeMenu"
              >
                <span class="menu-icon" aria-hidden="true">✎</span>
                <span>提示词版本</span>
              </router-link>
              <router-link
                to="/observability"
                class="user-menu-item"
                :class="{ active: route.path === '/observability' }"
                role="menuitem"
                @click="closeMenu"
              >
                <span class="menu-icon" aria-hidden="true">▤</span>
                <span>观测与用量</span>
              </router-link>
              <router-link
                to="/users"
                class="user-menu-item"
                :class="{ active: route.path === '/users' }"
                role="menuitem"
                @click="closeMenu"
              >
                <span class="menu-icon" aria-hidden="true">◎</span>
                <span>用户管理</span>
              </router-link>
              <router-link
                to="/feedback-regression"
                class="user-menu-item"
                :class="{ active: route.path === '/feedback-regression' }"
                role="menuitem"
                @click="closeMenu"
              >
                <span class="menu-icon" aria-hidden="true">↺</span>
                <span>反馈回归用例</span>
              </router-link>
            </template>
            <div class="user-menu-sep"></div>
            <button
              type="button"
              class="user-menu-item danger"
              role="menuitem"
              :disabled="loggingOut"
              @click="onLogout"
            >
              <span class="menu-icon" aria-hidden="true">↪</span>
              <span>{{ loggingOut ? "退出中…" : "退出登录" }}</span>
            </button>
          </div>
        </transition>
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
  position: relative;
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

.user-button {
  display: flex;
  align-items: center;
  gap: 9px;
  min-height: 40px;
  padding: 4px 8px 4px 4px;
  border: 1px solid transparent;
  border-radius: 999px;
  background: transparent;
  color: inherit;
  transition:
    background-color 0.18s ease,
    border-color 0.18s ease,
    box-shadow 0.18s ease;
}

.user-button:hover,
.user-button[aria-expanded="true"] {
  border-color: var(--border);
  background: var(--surface-soft);
  box-shadow: var(--shadow-xs);
}

.user-button:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.chevron {
  color: var(--text-muted);
  font-size: 12px;
  line-height: 1;
  transition: transform 0.18s ease;
}

.chevron.open {
  transform: rotate(180deg);
}

.avatar-lg {
  width: 38px;
  height: 38px;
  font-size: 14px;
}

.user-menu-identity {
  min-width: 0;
}

.user-menu-name {
  margin: 0;
  color: var(--text);
  font-size: 13.5px;
  font-weight: 650;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.user-menu-role {
  margin: 2px 0 0;
  color: var(--text-muted);
  font-size: 11px;
}

.user-menu {
  position: absolute;
  top: calc(100% + 10px);
  right: 0;
  z-index: 70;
  width: 248px;
  padding: 8px;
  border: 1px solid var(--border);
  border-radius: 16px;
  background: rgba(255, 255, 255, 0.98);
  box-shadow: var(--shadow-lg);
  backdrop-filter: blur(14px);
}

.user-menu-head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 10px 10px;
}

.user-menu-sep {
  height: 1px;
  margin: 6px;
  background: var(--border);
}

.user-menu-item {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 9px 10px;
  border: 0;
  border-radius: 10px;
  background: transparent;
  color: var(--text-secondary);
  font: inherit;
  font-size: 13px;
  text-align: left;
  text-decoration: none;
  transition:
    background-color 0.16s ease,
    color 0.16s ease;
}

.user-menu-item:hover,
.user-menu-item.active {
  background: var(--brand-50);
  color: var(--brand-600);
}

.user-menu-item.danger {
  color: var(--danger);
}

.user-menu-item.danger:hover {
  background: var(--danger-soft);
  color: var(--danger);
}

.user-menu-item:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.menu-icon {
  display: grid;
  place-items: center;
  width: 24px;
  height: 24px;
  flex-shrink: 0;
  border-radius: 7px;
  background: var(--surface-soft);
  color: var(--text-muted);
  font-size: 12px;
  line-height: 1;
}

.user-menu-item:hover .menu-icon,
.user-menu-item.active .menu-icon {
  background: var(--brand-100);
  color: var(--brand-600);
}

.user-menu-item.danger .menu-icon {
  background: var(--danger-soft);
  color: var(--danger);
}

.menu-pop-enter-active,
.menu-pop-leave-active {
  transition:
    opacity 0.16s ease,
    transform 0.16s ease;
}

.menu-pop-enter-from,
.menu-pop-leave-to {
  opacity: 0;
  transform: translateY(-6px) scale(0.98);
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
