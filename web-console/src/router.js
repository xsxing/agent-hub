import { createRouter, createWebHistory } from "vue-router";
import { useAuthStore } from "./stores/auth";
import LoginView from "./views/LoginView.vue";
import ResumeView from "./views/ResumeView.vue";
import AgentView from "./views/AgentView.vue";
import SkillsView from "./views/SkillsView.vue";
import KnowledgeView from "./views/KnowledgeView.vue";
import KnowledgeTasksView from "./views/KnowledgeTasksView.vue";
import UsersView from "./views/UsersView.vue";
import SettingsView from "./views/SettingsView.vue";
import MemoryView from "./views/MemoryView.vue";
import ObservabilityView from "./views/ObservabilityView.vue";
import PromptsView from "./views/PromptsView.vue";
import FeedbackRegressionView from "./views/FeedbackRegressionView.vue";
import SharedSessionView from "./views/SharedSessionView.vue";

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: "/", redirect: "/agents/chat" },
    { path: "/login", name: "login", component: LoginView },
    // 公开只读分享页：无鉴权布局，令牌即能力（后端校验撤销/过期）
    {
      path: "/shared/:token",
      name: "shared-session",
      component: SharedSessionView,
      meta: { public: true },
    },
    // 聊天与助手已合并：/chat 兼容重定向到统一对话页
    { path: "/chat", redirect: "/agents/chat" },
    { path: "/resume", name: "resume", component: ResumeView },
    { path: "/agents/:name?", name: "agents", component: AgentView },
    { path: "/skills", name: "skills", component: SkillsView },
    { path: "/knowledge", name: "knowledge", component: KnowledgeView },
    { path: "/knowledge/tasks", name: "knowledge-tasks", component: KnowledgeTasksView },
    { path: "/memories", name: "memories", component: MemoryView },
    { path: "/settings", name: "settings", component: SettingsView, meta: { admin: true } },
    { path: "/prompts", name: "prompts", component: PromptsView, meta: { admin: true } },
    { path: "/users", name: "users", component: UsersView, meta: { admin: true } },
    { path: "/observability", name: "observability", component: ObservabilityView, meta: { admin: true } },
    {
      path: "/feedback-regression",
      name: "feedback-regression",
      component: FeedbackRegressionView,
      meta: { admin: true },
    },
    { path: "/:pathMatch(.*)*", redirect: "/agents/chat" },
  ],
});

// 全局前置守卫：
// - 未登录访问受保护页面 → 跳 /login，用 redirect 参数记住原目标
// - 已登录访问 /login → 跳 /chat
router.beforeEach((to) => {
  const auth = useAuthStore();
  const isPublic = Boolean(to.meta && to.meta.public === true);
  if (to.path !== "/login" && !isPublic && !auth.accessToken) {
    return { path: "/login", query: { redirect: to.fullPath } };
  }
  // 管理员页面：非管理员重定向到统一对话页
  if (to.meta.admin && auth.user?.role !== "admin") {
    return { path: "/agents/chat" };
  }
  if (to.path === "/login" && auth.accessToken) {
    return { path: "/agents/chat" };
  }
  return true;
});

export default router;
