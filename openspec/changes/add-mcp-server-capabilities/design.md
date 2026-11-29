# Design

## Context

- `/mcp` 是 `hub-server/hub_server/mcp_endpoint.py` 中的手写 Flask JSON-RPC，只实现 `initialize` / `ping` / `tools/list` / `tools/call`，每个请求独立处理。
- 工具注册在 `hub_server.tools.TOOLS`，工具处理函数使用 Flask 的 `g.user`、`current_app.config` 与 SQLAlchemy session。
- 鉴权由 `hub_server.auth.user_from_access_token` 完成，依赖 Flask app context。
- Tool Bridge 使用官方 `mcp` 客户端的 `streamable_http_client`，`mcp==2.3.0`；该 SDK 已提供 `mcp.server.mcpserver.MCPServer`、`streamable_http_app`、`sse_app`、resources/prompts 与 `Context.report_progress`。
- Hub Server 当前由 gunicorn（sync worker）提供 Flask `/api` 与 `/mcp`；gateway 只代理 `/api`。

## Goals / Non-Goals

**Goals:**

- 在同一 `/mcp` 路径和同一 Hub Server 端口上提供标准 MCP 传输、resources、prompts 与进度通知。
- 保持现有 tools 契约、Bearer 鉴权和 Tool Bridge 客户端不变。
- 复用现有 Flask app（配置、DB、用户、工具），避免复制业务逻辑。
- 让 SSE 与 Streamable HTTP 都能被外部 MCP 客户端使用。

**Non-Goals:**

- 不引入 OAuth 授权服务器、动态客户端注册或 scope 体系；继续使用现有 Bearer token。
- 不改变工具的业务语义、数据库 schema 或用户管理 API。
- 不把 Hub Server 的 `/api` 迁移到 ASGI 重写；Flask 应用保留。
- 不实现服务端主动推送所有工具进度；只对携带 `progressToken` 的调用发通知。

## Decisions

### 1. 单个 ASGI 进程：Starlette 挂载 MCPServer + Flask WSGI

新增 `hub_server/asgi.py`：

- 创建现有 Flask app（`create_app()`），用 `a2wsgi.WSGIMiddleware` 挂到 `/api`（以及 `/health` 等非 MCP 路径）。
- 用 `mcp.server.mcpserver.MCPServer` 构建 MCP app：
  - `streamable_http_app(streamable_http_path="/mcp", stateless_http=False)` 挂到 `/mcp`；
  - `sse_app(sse_path="/sse", message_path="/messages/")` 挂到 `/sse` 与 `/messages/`。
- 顶层 Starlette 路由顺序：`/mcp` → `/sse` → `/messages/` → Flask WSGI fallback。
- 自定义 lifespan 组合 MCP 两个 app 的 lifespan；Flask 无 lifespan。
- Dockerfile CMD 从 gunicorn 改为 `uvicorn hub_server.asgi:app --host 0.0.0.0 --port 8000`。

- 理由：保持 `/mcp` 和 8000 端口不变，Tool Bridge 与现有客户端无需改 URL；不新增服务/端口。
- 替代方案：新增独立 `mcp-server` ASGI 服务/端口。放弃，因为要改 Tool Bridge 配置、gateway 路由和部署拓扑，且鉴权/DB 需要在两个进程重复初始化。
- 风险：MCP 两个 Starlette app 的 lifespan 组合需要验证；实现任务中先做最小 spike，再接入。

### 2. 鉴权在 ASGI 层完成，业务复用 Flask app context

- 新增 ASGI 中间件：读取 `Authorization: Bearer`，在 `flask_app.app_context()` 中调用 `user_from_access_token`；成功把用户写入 MCP `request.state` 或 `Context` 的 request state。
- 所有 tools/resources/prompts handler 在 `flask_app.app_context()` 中执行，并设置 `g.user`，使现有工具与 ORM 代码无需重写。
- 缺失/无效令牌返回 401 + `WWW-Authenticate: Bearer`；不进入 MCP 协议处理。
- 日志只记录失败原因，不记录完整 token。

- 理由：复用现有鉴权与数据库代码；避免 OAuth 迁移。
- 替代方案：在 MCP 工具函数内逐个鉴权。放弃，因为每个入口重复且容易漏。

### 3. 工具包装层复用 `TOOLS`，并支持进度

- 启动时遍历 `hub_server.tools.TOOLS`，用 `MCPServer.add_tool` 注册异步包装函数；包装函数：
  1. 建立 Flask app context / `g.user`；
  2. 如果 `Context` 提供 `progressToken`，先 `report_progress(0, total=1)`；
  3. 用 `asyncio.to_thread` 调用现有同步 `call_tool`（避免阻塞事件循环）；
  4. 结束前 `report_progress(1, total=1)`；
  5. 返回 SDK 的 `TextContent` / `isError` 形状，与旧 `tools/call` 结果一致。
- 工具名、描述、`inputSchema` 直接来自 `TOOLS`，不重复维护。
- 错误映射：业务错误 `isError=true`；未知工具/参数错误返回协议错误或工具错误，保持旧行为。
- 进度只对带 token 的调用发送；没有 token 不发送任何通知。

- 理由：工具业务零改动；进度通知是协议能力而非业务逻辑。
- 替代方案：为每个工具单独写 async handler。放弃，维护成本高且易漂移。

### 4. Resources 与 prompts 使用现有用户/数据权限

资源 URI：

- `agent-hub://health`：服务状态、工具数；
- `agent-hub://users/me`：当前用户 id/username/role；
- `agent-hub://orders/{id}`：按用户归属读取订单；
- `agent-hub://resumes/{id}`：按用户归属读取简历。

`resources/list` 返回当前用户可读的实例与模板；`resources/read` 校验归属，跨用户返回 MCP 错误，不泄漏内容。

Prompts：

- `summarize-orders`：参数 `status?`，生成“按状态总结订单”的提示；
- `improve-resume`：参数 `resume_id?` / `content?`，生成简历优化提示。

- 理由：给客户端真实可用的 resources/prompts，而不是只声明能力。
- 替代方案：只返回静态 demo 资源。放弃，无法验证权限与真实数据路径。

### 5. 传输与 gateway

- `streamable_http_app` 处理 `POST /mcp`；`sse_app` 处理 `GET /sse` 与 `POST /messages/`。
- gateway nginx 增加：
  - `location /mcp` → `UPSTREAM_HUB_SERVER`，关闭缓冲、延长读超时；
  - `location /sse` 与 `location /messages/` → 同一上游，`proxy_buffering off`，`proxy_read_timeout` 至少 1h。
- 现有 `/api` 路由不变；MCP 与 API 共用 8000 端口。
- Tool Bridge 的 `HUB_SERVER_MCP_URL` 保持 `http://hub-server:8000/mcp`，无需修改。

### 6. 兼容与版本

- `serverInfo.name` 保持 `hub-server`；协议版本沿用 SDK 默认协商。
- 旧 JSON-RPC 客户端经 Streamable HTTP 继续工作；SSE 是新增传输。
- 不在 `/mcp` 上要求 `Accept` 中同时包含两种类型；SDK 负责内容协商。
- Tool Bridge 的现有 streamable_http 客户端必须通过回归测试。

## Risks / Trade-offs

- [MCP 两个 Starlette app 的 lifespan 冲突] → 先做 spike，用组合 lifespan；若无法合并，退化为只挂 Streamable HTTP（SSE 另起 app），并在任务中记录。
- [Flask WSGI 挂载与 ASGI 路由顺序] → 先注册 MCP 路由，再挂 Flask fallback；测试 `/api` 与 `/mcp` 同时可用。
- [同步 DB 操作阻塞事件循环] → 所有工具/资源处理用 `asyncio.to_thread`，每线程独立 Flask app context。
- [SSE 被 nginx 缓冲/超时] → gateway 关闭 `proxy_buffering`，读超时 ≥1h；SSE 冒烟必须覆盖。
- [Bearer 鉴权在 ASGI/Flask 两套上下文中的差异] → 统一用 `user_from_access_token` + app context；401 测试覆盖所有传输。
- [工具错误形状变化] → 包装层复用 `call_tool` 的 `(text, is_error)`，保持 `TextContent` + `isError`。
- [OAuth 客户端无法使用] → 明确非目标；现有 Bearer 客户端不受影响。

## Migration Plan

- 无数据库迁移。
- 新增 hub-server 依赖并重建镜像；entrypoint 改为 uvicorn；gateway 配置更新。
- 现有 `/api`、tools 与 Tool Bridge 路径不变；回滚时恢复旧镜像/提交。
- 先本地验证 Streamable HTTP + Tool Bridge，再验证 SSE 与 gateway。

## Open Questions

（无。）
