# mcp-demo 前端

`mcp-demo` 仓库里的前端应用（Vue 3 + Vite + Pinia + vue-router），调用同仓库的三个后端服务：
`mcp-server/`（项目一，MCP 服务端 + 用户认证）、`mcp-client/`（项目二，MCP 调用方）、
`agent/`（项目三，聊天与简历 agent）。

## 安装与启动

需要 Node 22+ 与 npm。

```bash
cd frontend
npm install
npm run dev        # http://localhost:5173
npm run build      # 产物输出到 dist/
```

## 与后端联调

前端请求一律使用相对路径（同源），不写死主机和端口：

- **开发时**：由 Vite dev server 代理（规则见 `vite.config.js`）——
  - `/api/auth` → `http://127.0.0.1:8001`（项目一认证服务，`mcp-server/`）
  - 其余 `/api` → `http://127.0.0.1:8003`（项目三 agent 服务，`agent/`，聊天/简历接口）
- **部署时**：由 nginx 按相同规则反向代理（见 `frontend/nginx.conf`，Task 11 提供）。

后端服务在同仓库的三个子项目里，按各自 README 启动（8001 / 8002 / 8003）；
其中 8003 需要设置 `DEEPSEEK_API_KEY`。三个服务全部就绪后，`npm run dev` 即可完整联调。

## 认证与令牌管理

- 登录态（access token / refresh token / 用户信息）持久化在 `localStorage`，key 为 `mcp_demo_auth`。
- 所有请求经 `src/api.js` 的 `request(path, { method, body, auth })` 发出：默认带
  `Authorization: Bearer <accessToken>`；遇 401 时用 refresh token 刷新一次并重放原请求。
- refresh token 一次一换，并发的多个 401 共享同一次刷新（单飞 promise）。
- 刷新失败或重放仍 401：清空登录态并跳转 `/login`（不会循环）。
- 登出时会同时清除会话 key（`mcp_chat_session`、`mcp_resume_session`），避免换账号后串用历史会话。

## 手动验收清单

见本文件「手动验收清单」小节，由 Task 10 补充完整内容（覆盖 Review Focus 的 5 条，
含 DOMPurify XSS、会话串号等检查项）。当前可先做基本冒烟：

- [ ] `npm run dev` 后打开 http://localhost:5173 ，未登录自动跳转 `/login`
- [ ] 注册新用户 → 自动登录 → 跳转 `/chat`
- [ ] 刷新页面后仍保持登录（token 持久化生效）
- [ ] 登出后回到 `/login`，再刷新仍保持登出
