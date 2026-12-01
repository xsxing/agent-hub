import { createApp } from "vue";
import { createPinia } from "pinia";
import App from "./App.vue";
import router from "./router";
import "./assets/main.css";
import { useAuthStore, restoreAuth, clearConversationKeys } from "./stores/auth";
import {
  setTokenProvider,
  setAuthHooks,
  setUnauthorizedHandler,
} from "./api";
import { configureWorkspaceRouter } from "./stores/workspace";

const app = createApp(App);

app.use(createPinia());

// 恢复持久化登录态：必须在 app.use(router) 之前，
// 这样首次导航经过路由守卫时就能看到已恢复的 token
restoreAuth();

app.use(router);

// 工作区 store 需要同步 ?workspace=&session=；注入 router 避免静态循环 import
configureWorkspaceRouter(router);

// api.js 与 auth store 通过注入解耦，避免循环 import
setTokenProvider(() => useAuthStore().accessToken);
setAuthHooks({
  readRefreshToken: () => useAuthStore().refreshToken,
  writeTokens: (data) =>
    useAuthStore().setTokens({ accessToken: data.access_token, refreshToken: data.refresh_token }),
  wipe: () => {
    const auth = useAuthStore();
    auth.accessToken = "";
    auth.refreshToken = "";
    auth.user = null;
    try {
      window.localStorage.removeItem("hub_server_auth");
    } catch {
      // localStorage 不可用时忽略
    }
    // 会话 key 的清理逻辑与 store.logout() 同一来源，避免两处漂移
    clearConversationKeys();
  },
});
setUnauthorizedHandler(() => router.push("/login"));

app.mount("#app");
