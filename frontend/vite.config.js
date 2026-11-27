import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";

// 开发代理（部署时由 nginx 按同样规则反向代理，见 frontend/nginx.conf）：
//   /api/auth → 项目一（mcp-server，认证服务，8001）
//   其余 /api → 项目三（agent，8003）
export default defineConfig({
  plugins: [vue()],
  server: {
    port: 5173,
    proxy: {
      "/api/auth": {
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
