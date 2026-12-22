import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";

// 开发代理（仅本地 Vite 使用；部署路由以 gateway/nginx/default.conf.template 为准）：
//   /api/auth、/api/admin → Hub Server（hub-server，认证 + 用户/模型配置管理，8001）
//   /api/admin/observability、/api/admin/usage、/api/admin/quotas、/api/admin/prompts、/api/admin/feedback
//     → Agent Runtime（看板/配额/提示词版本/反馈导出等管理接口，8003）
//   /api/model-config/options、/api/model-config/providers → Hub Server（登录用户可读的模型选项/预设，8001）
//   其余 /api → Agent Runtime（agent-runtime，8003）
//
// 注意：只暴露 /api/model-config/options；/api/model-config/current 含明文 Key，
// 仅供 agent 经Tool Bridge内部转发，绝不从浏览器入口可达。
export default defineConfig({
  plugins: [vue()],
  server: {
    port: 5173,
    proxy: {
      "/api/auth": {
        target: "http://127.0.0.1:8001",
        changeOrigin: true,
      },
      "/api/admin/observability": {
        target: "http://127.0.0.1:8003",
        changeOrigin: true,
      },
      "/api/admin/usage": {
        target: "http://127.0.0.1:8003",
        changeOrigin: true,
      },
      "/api/admin/quotas": {
        target: "http://127.0.0.1:8003",
        changeOrigin: true,
      },
      "/api/admin/prompts": {
        target: "http://127.0.0.1:8003",
        changeOrigin: true,
      },
      "/api/admin/feedback": {
        target: "http://127.0.0.1:8003",
        changeOrigin: true,
      },
      "/api/admin": {
        target: "http://127.0.0.1:8001",
        changeOrigin: true,
      },
      "/api/model-config/options": {
        target: "http://127.0.0.1:8001",
        changeOrigin: true,
      },
      "/api/model-config/providers": {
        target: "http://127.0.0.1:8001",
        changeOrigin: true,
      },
      "/api": {
        target: "http://127.0.0.1:8003",
        changeOrigin: true,
      },
    },
  },
});
