import { createRouter, createWebHistory } from "vue-router";
import { useAuthStore } from "./stores/auth";
import LoginView from "./views/LoginView.vue";
import ChatView from "./views/ChatView.vue";
import ResumeView from "./views/ResumeView.vue";

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: "/", redirect: "/chat" },
    { path: "/login", name: "login", component: LoginView },
    { path: "/chat", name: "chat", component: ChatView },
    { path: "/resume", name: "resume", component: ResumeView },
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
  if (to.path === "/login" && auth.accessToken) {
    return { path: "/chat" };
  }
  return true;
});

export default router;
