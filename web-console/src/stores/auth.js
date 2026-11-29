import { defineStore } from "pinia";
import { loginRequest, registerRequest, logoutRequest } from "../api";

const STORAGE_KEY = "hub_server_auth";
// 会话 key 由 Task 9 的页面写入；登出时一并清除，避免换账号后串用历史会话
const SESSION_KEYS = ["agent_runtime_chat_session", "agent_runtime_resume_session"];

function clearSessionKeys() {
  try {
    for (const key of SESSION_KEYS) {
      window.localStorage.removeItem(key);
    }
  } catch {
    // localStorage 不可用时忽略
  }
}

function readStored() {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return { accessToken: "", refreshToken: "", user: null };
    const data = JSON.parse(raw);
    return {
      accessToken: typeof data.accessToken === "string" ? data.accessToken : "",
      refreshToken: typeof data.refreshToken === "string" ? data.refreshToken : "",
      user: data.user && typeof data.user === "object" ? data.user : null,
    };
  } catch {
    // localStorage 不可用或内容损坏时按未登录处理
    return { accessToken: "", refreshToken: "", user: null };
  }
}

function persist(state) {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
  } catch {
    // 写不进去就只保留内存态
  }
}

export const useAuthStore = defineStore("auth", {
  state: () => ({
    accessToken: "",
    refreshToken: "",
    user: null,
  }),
  actions: {
    /** 启动时从 localStorage 恢复登录态（main.js 调用） */
    restore() {
      const stored = readStored();
      this.accessToken = stored.accessToken;
      this.refreshToken = stored.refreshToken;
      this.user = stored.user;
    },

    /** 登录成功后写入状态并持久化（api.js 调用） */
    setSession({ accessToken, refreshToken, user }) {
      this.accessToken = accessToken || "";
      this.refreshToken = refreshToken || "";
      this.user = user || null;
      persist({ accessToken: this.accessToken, refreshToken: this.refreshToken, user: this.user });
    },

    /** 更新令牌（401 刷新成功后由 api.js 调用） */
    setTokens({ accessToken, refreshToken }) {
      this.accessToken = accessToken || "";
      this.refreshToken = refreshToken || "";
      persist({ accessToken: this.accessToken, refreshToken: this.refreshToken, user: this.user });
    },

    /** 登录：成功返回 user，失败抛 Error（message 已是可读中文） */
    async login(username, password) {
      const data = await loginRequest(username, password);
      // 后端返回 snake_case（access_token / refresh_token），store 内部用 camelCase
      this.setSession({
        accessToken: data.access_token,
        refreshToken: data.refresh_token,
        user: data.user,
      });
      return this.user;
    },

    /** 注册：成功返回新用户信息（不自动置登录态） */
    async register(username, password) {
      return await registerRequest(username, password);
    },

    /** 登出：撤销 refresh token（尽力而为），清空本地登录态与会话 key */
    async logout() {
      const refreshToken = this.refreshToken;
      if (refreshToken) {
        try {
          await logoutRequest(refreshToken);
        } catch {
          // 撤销失败不阻塞登出——本地状态必须清掉
        }
      }
      this.accessToken = "";
      this.refreshToken = "";
      this.user = null;
      try {
        window.localStorage.removeItem(STORAGE_KEY);
      } catch {
        // localStorage 不可用时忽略
      }
      clearSessionKeys();
    },
  },
});

let restored = false;

/** 在 Pinia 安装后调用一次：恢复持久化登录态 */
export function restoreAuth() {
  if (restored) return;
  restored = true;
  useAuthStore().restore();
}

/** 清除两个会话 key（main.js 的 api.js wipe 钩子复用，单一来源） */
export function clearConversationKeys() {
  clearSessionKeys();
}
