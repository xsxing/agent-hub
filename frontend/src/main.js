import { createApp } from "vue";
import { createPinia } from "pinia";
import App from "./App.vue";
import router from "./router";
import "./assets/main.css";
import { useAuthStore } from "./stores/auth";
import {
  setTokenProvider,
  setAuthHooks,
  setUnauthorizedHandler,
} from "./api";

const app = createApp(App);

app.use(createPinia());
app.use(router);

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
      window.localStorage.removeItem("mcp_demo_auth");
      window.localStorage.removeItem("mcp_chat_session");
      window.localStorage.removeItem("mcp_resume_session");
    } catch {
      // localStorage 不可用时忽略
    }
  },
});
setUnauthorizedHandler(() => router.push("/login"));

app.mount("#app");
