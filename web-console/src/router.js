import { createRouter, createWebHistory } from "vue-router";
import { useAuthStore } from "./stores/auth";
import LoginView from "./views/LoginView.vue";
import ChatView from "./views/ChatView.vue";
import ResumeView from "./views/ResumeView.vue";
import AgentView from "./views/AgentView.vue";
import SkillsView from "./views/SkillsView.vue";
import KnowledgeView from "./views/KnowledgeView.vue";
import KnowledgeTasksView from "./views/KnowledgeTasksView.vue";
import UsersView from "./views/UsersView.vue";
import SettingsView from "./views/SettingsView.vue";
import MemoryView from "./views/MemoryView.vue";

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: "/", redirect: "/chat" },
    { path: "/login", name: "login", component: LoginView },
    { path: "/chat", name: "chat", component: ChatView },
    { path: "/resume", name: "resume", component: ResumeView },
    { path: "/agents/:name?", name: "agents", component: AgentView },
    { path: "/skills", name: "skills", component: SkillsView },
    { path: "/knowledge", name: "knowledge", component: KnowledgeView },
    { path: "/knowledge/tasks", name: "knowledge-tasks", component: KnowledgeTasksView },
    { path: "/memories", name: "memories", component: MemoryView },
    { path: "/settings", name: "settings", component: SettingsView, meta: { admin: true } },
    { path: "/users", name: "users", component: UsersView, meta: { admin: true } },
    { path: "/:pathMatch(.*)*", redirect: "/chat" },
  ],
});

// 全局前置守卫：
// - 未登录访问受保护页面 → 跳 /login，用 redirect 参数记住原目标
// - 已登录访问 /login → 跳 /chat
router.beforeEach((to) => {
  const auth = useAuthStore();
  if (to.path !== "/login" && !auth.accessToken) {
    return { path: "/login", query: { redirect: to.fullPath } };
  }
  // 管理员页面：非管理员重定向到 /chat
  if (to.meta.admin && auth.user?.role !== "admin") {
    return { path: "/chat" };
  }
  if (to.path === "/login" && auth.accessToken) {
    return { path: "/chat" };
  }
  return true;
});

export default router;
