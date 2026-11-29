# Proposal

## Why

`/mcp` 目前是手写的 Flask JSON-RPC 实现，只支持 `initialize` / `ping` / `tools/list` / `tools/call`：没有 resources、prompts、进度通知，也不能维持 SSE 长连接。外部 MCP 客户端无法使用这些标准能力，README「已知限制」第 1 条一直存在。

## What Changes

- 用官方 `mcp` SDK 的 `mcp.server.mcpserver.MCPServer` 替换手写 `/mcp` JSON-RPC 实现，保留现有 tools 与 Bearer 鉴权。
- 同时提供两种传输：
  - Streamable HTTP：`/mcp`
  - SSE：`/sse` + `/messages/`
- 新增 resources：`agent-hub://health`、`agent-hub://users/me`、`agent-hub://orders/{id}`、`agent-hub://resumes/{id}`；读取时沿用用户归属校验。
- 新增 prompts：`summarize-orders`、`improve-resume`。
- 新增进度通知：tools 调用带 `progressToken` 时，至少发送开始/结束进度；长任务可发送中间进度。
- 保持 `tools/list` / `tools/call` 的名称、参数 schema、结果形状和错误语义不变；Tool Bridge 现有的 Streamable HTTP 客户端继续可用。
- Hub Server 增加 ASGI 运行入口（uvicorn）并由同一进程挂载 Flask `/api` 与 MCP ASGI app；gateway 增加 `/mcp`、`/sse`、`/messages/` 路由。
- 不引入 OAuth：继续使用现有 Bearer access token；OAuth 授权服务器不在本次范围。

## Capabilities

### New Capabilities

- `mcp-server-capabilities`: 定义 `/mcp` 的传输、工具兼容、resources、prompts、进度通知与 Bearer 鉴权契约。

### Modified Capabilities

（无。`/mcp` 的行为在本次之前没有正式 spec；不修改 `openspec/specs/` 下已有规范。）

## Impact

- 后端：`hub-server/hub_server/mcp_endpoint.py`（替换）、新增 ASGI/MCP app、`app.py`/wsgi 入口、tools 注册与鉴权复用。
- 依赖：hub-server 增加 `mcp`、`starlette`、`uvicorn`、WSGI 适配依赖（如 `a2wsgi`）。
- 部署：hub-server 镜像 entrypoint/CMD 改为 uvicorn；gateway nginx 增加 MCP 路由；compose 健康检查与端口不变。
- 客户端：Tool Bridge 继续用 Streamable HTTP；新增 SSE 客户端支持；旧 JSON-RPC 请求经 Streamable HTTP 保持兼容。
- 文档与测试：README、`docs/agent-framework.md`、MCP 协议测试、resources/prompts/进度测试、gateway 冒烟。
- 无数据库 schema 变更，无数据迁移。
