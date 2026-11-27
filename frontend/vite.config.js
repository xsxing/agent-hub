import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";

// 开发代理（部署时由 nginx 按同样规则反向代理，见 frontend/nginx/default.conf.template）：
//   /api/auth、/api/admin → 项目一（mcp-server，认证 + 用户/模型配置管理，8001）
//   /api/model-config/options、/api/model-config/providers → 项目一（登录用户可读的模型选项/预设，8001）
//   其余 /api → 项目三（agent，8003）
//
// 注意：只暴露 /api/model-config/options；/api/model-config/current 含明文 Key，
// 仅供 agent 经项目二内部转发，绝不从浏览器入口可达。
export default defineConfig({
  plugins: [vue()],
  server: {
    port: 5173,
    proxy: {
      "/api/auth": {
        target: "http://127.0.0.1:8001",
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
