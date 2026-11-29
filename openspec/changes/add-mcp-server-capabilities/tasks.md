# Tasks

## 1. 依赖与 ASGI 骨架

- [x] 1.1 在 `hub-server/pyproject.toml` 增加 `mcp`、`starlette`、`uvicorn`、`a2wsgi` 依赖，运行 `uv lock`；验证 `uv run python -c "import mcp.server.mcpserver, starlette, uvicorn, a2wsgi"` 成功，`scripts/requirements.sh` 重新导出 hub-server requirements。
- [x] 1.2 新增 `hub-server/hub_server/asgi.py`：构建现有 `create_app()`，用 `a2wsgi.WSGIMiddleware` 挂 Flask 到非 MCP 路径；验证 uvicorn 启动后 `GET /api/health` 与 `POST /api/auth/login` 仍正常。
- [x] 1.3 保留 `hub_server.wsgi:app` 作为测试/兼容入口；验证现有 `tests/test_auth.py`、`tests/test_mcp_endpoint.py` 在过渡期仍可运行，或明确改为新入口。

## 2. MCP app、工具与鉴权

- [x] 2.1 新增 `hub-server/hub_server/mcp_app.py`：用 `MCPServer` 创建应用，遍历 `hub_server.tools.TOOLS` 注册工具，保持工具名与 `inputSchema`；验证 Streamable HTTP 的 `initialize`、`tools/list`、`tools/call` 与旧结果一致。
- [x] 2.2 在 ASGI 层实现 Bearer 中间件：在 Flask app context 中调用 `user_from_access_token`，把用户写入请求上下文；验证缺失/无效令牌返回 401 + `WWW-Authenticate`，有效令牌可执行工具。
- [x] 2.3 工具包装层使用 `asyncio.to_thread` 调用现有 `call_tool`，并在带 `progressToken` 时发送开始/结束进度；验证带 token 收到通知、不带 token 不发送、业务错误仍为 `isError=true`。

## 3. Resources 与 Prompts

- [x] 3.1 注册 `agent-hub://health`、`agent-hub://users/me`、`agent-hub://orders/{id}`、`agent-hub://resumes/{id}` 与模板；读取时校验用户归属。验证自己的资源可读、跨用户资源不泄漏、`resources/list` 含当前用户资源。
- [x] 3.2 注册 `summarize-orders` 与 `improve-resume` prompts，声明参数并返回消息列表；验证 `prompts/list`、合法 `prompts/get` 与缺少必填参数的协议错误。
- [x] 3.3 为 resources/prompts 增加权限与错误测试；验证未认证请求返回 401，不执行数据读取。

## 4. 传输、部署与 Gateway

- [x] 4.1 在 `mcp_app.py` 同时提供 `streamable_http_app` 与 `sse_app`，顶层 ASGI 路由 `/mcp`、`/sse`、`/messages/` + Flask fallback；组合 lifespan。验证 Streamable HTTP 与 SSE 初始化/工具调用都可用。
- [x] 4.2 `hub-server/Dockerfile` CMD 改为 `uvicorn hub_server.asgi:app`，保留 healthcheck；验证镜像构建、`/api/health` 与 `/mcp` 同时可用。
- [x] 4.3 `gateway/nginx/default.conf.template` 增加 `/mcp`、`/sse`、`/messages/` 到 Hub Server 的路由，SSE 关闭 `proxy_buffering` 并将读超时设为 ≥1h；验证 gateway 路径可达、SSE 不被缓冲。
- [x] 4.4 `deploy/docker-compose.yml` 与 README 更新启动命令/健康检查；验证 `docker compose up -d --build hub-server gateway` 后两个入口都 200/可用。

## 5. 兼容、测试与文档

- [x] 5.1 Tool Bridge 回归：用现有 `tool_bridge.client.McpClient` 连接新 `/mcp`，验证 `list_tools`/`call_tool` 与错误映射不变；运行 `tests/test_mcp_endpoint.py`、`tests/test_mcp_client_forward.py`、`tests/test_integration.py`。
- [x] 5.2 新增 MCP 协议测试：Streamable HTTP 与 SSE、resources、prompts、进度通知、401、内容协商、工具错误；验证覆盖上述场景。
- [x] 5.3 更新 `README.md`、`docs/agent-framework.md`：MCP 传输、resources/prompts、进度、网关路径、OAuth 非目标。验证文档中的 curl/MCP 客户端示例可执行。
- [ ] 5.4 远端 `192.168.192.14` 部署后冒烟：Tool Bridge 真调工具、SSE 客户端连接、resources/prompts 读取、401；确认 compose 全 healthy、gateway 200。

## Workflow follow-up

- 完成 review 后归档 `add-mcp-server-capabilities`。
- 与 `reuse-mcp-connections`、`add-workspace-sandbox` 分开实施与回滚；本变更不依赖另外两个。
