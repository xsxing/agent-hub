# Proposal

## Why

四个 Python 服务（hub-server、tool-bridge、agent-runtime、sandbox）目前基于 Flask 同步 WSGI 栈，其中 hub-server 已经为了 MCP 引入 Starlette 并用 `a2wsgi` 反向包裹 Flask，形成两套 Web 栈并存的过渡形态。Flask 缺少原生异步、请求校验与 OpenAPI 能力，随着流式响应、MCP、后台任务和并发工具调用增多，同步模型与手工校验的维护成本持续上升。现在把四个服务统一迁移到 FastAPI + ASGI 异步栈，可以消除双栈适配层、统一错误与鉴权契约，并为后续流式与并发能力打基础。

## What Changes

- **BREAKING**（内部实现）：四个服务的 Web 入口由 Flask/WSGI 全量替换为 FastAPI/ASGI；`wsgi.py`、gunicorn、`a2wsgi` 适配层全部移除，统一由 uvicorn 启动。
- **BREAKING**（数据库层）：`Flask-SQLAlchemy` 换成 SQLAlchemy 2.0 异步栈（`AsyncSession` + `asyncpg`），模型改为 `DeclarativeBase`，请求级 Session 通过 FastAPI 依赖注入；Alembic 迁移保留同步连接执行。
- **BREAKING**（测试）：49 个测试模块中的 Flask `test_client` 改为 `httpx.AsyncClient` + `ASGITransport`；测试夹具改为 async app 工厂。
- 路由从 Blueprint 改为 `APIRouter`；请求解析、查询参数与请求体改用 Pydantic 模型校验，替换手写 `request.get_json` / `isinstance` 校验。
- 统一错误响应契约：REST 业务错误统一通过 FastAPI `HTTPException` 抛出，响应体为 `{"detail": {"code": "<稳定错误码>", "message": "<中文说明>"}}`；请求参数校验失败保留 FastAPI 默认 422 `{"detail": [{"loc", "msg", "type"}]}`。保留现有业务错误码（如 `session_busy`、`embedding_not_configured`）与状态码语义。
- 每个服务新增 OpenAPI 文档：`/openapi.json`、`/docs`（sandbox 默认关闭或仅内网开启，避免暴露内部契约）。
- 鉴权从 `before_request` / `g.user` 改为 FastAPI 依赖（Bearer → 用户上下文），MCP 传输继续在 ASGI 层完成鉴权。
- Tool Bridge 的 MCP 客户端连接池改为异步实现；sandbox 的 Docker 调用（同步 SDK）通过 `to_thread` 或线程池执行，不阻塞事件循环。
- **BREAKING**（接口精简）：删除历史兼容接口与兼容层——移除 `/api/chat`、`/api/resume/chat` 及其重复的 `messages` / `model-config` 路由，统一使用 `/api/agents/{name}/chat/...`；`web-console` 同步切换。删除 `chat_agent.py`、`resume_agent.py`、`_SessionGateway`、`provider="compat"`、同步 executor/callable 兼容、`extensions.db` 别名等内部包装。
- 删除可选/兼容开关：`AGENT_MCP_DIRECT`（fastmcp 直连）、`MCP_PATH`（固定 `/mcp`）、Tool Bridge 旧凭据文件自动迁移，以及 `postgresql+psycopg://` → `postgresql+asyncpg://` 的 URL 规范化；compose 与文档统一使用 asyncpg 连接串。
- 路径参数统一为 FastAPI 语法、补齐请求/响应模型；`web-console` 随契约调整同步修改。
- 部署层：Dockerfile 启动命令、compose 健康检查、README 与架构说明同步更新。

## Capabilities

### New Capabilities
- `service-runtime`: 定义四个 Python 服务统一的 FastAPI/ASGI 运行时契约：异步请求处理与异步数据库访问、统一错误响应、统一鉴权依赖、健康检查与 OpenAPI 暴露规则，以及 JSON 序列化与并发边界。

### Modified Capabilities
- `agent-runtime`: "统一 API 与旧端点兼容" 的要求调整为：只保留 `/api/agents/{name}/chat/...` 统一接口，删除旧聊天/简历兼容端点；错误体统一走 `service-runtime` 的错误契约，前端同步切换。

## Impact

- **代码**：
  - `hub-server/hub_server/*`：`app.py`、`auth.py`、`admin.py`、`model_config*.py`、`mcp_endpoint.py`、`mcp_app.py`、`extensions.py`、`models.py`
  - `tool-bridge/tool_bridge/*`：`app.py`、`client.py`、`pool.py`、`call.py`、`wsgi.py`
  - `agent-runtime/agent_runtime/*`：`app.py`、`chat_agent.py`、`resume_agent.py`、`knowledge/api.py`、`skills/api.py`、`extensions.py`、`models.py`、`framework/persistence.py`、`framework/llm.py`、`framework/tools.py`、alembic `env.py`
  - `web-console/src/api/agent.js`、`web-console/src/api/model.js`：旧聊天/简历端点切换到统一 agent API
  - `sandbox/`：`service.py`、`docker_sandbox.py` 调用边界、`runtime/workspace_ops.py`
  - `tests/`：全部 Flask `test_client` 夹具与断言
- **依赖**：移除 `Flask`、`Flask-SQLAlchemy`、`Flask-Cors`、`gunicorn`、`a2wsgi`；新增 `fastapi`、`uvicorn`、`sqlalchemy[asyncio]`、`asyncpg`、`httpx`（测试与内部调用）、`pydantic-settings`（如采用）。
- **部署**：`deploy/docker-compose.yml`、四个 `Dockerfile`、健康检查与启动命令；`gateway` 路由契约不变。
- **前端**：`web-console/src/api.js` 改为解析 FastAPI 标准错误体（`detail` 字符串/对象/422 数组）；聊天/简历页切换到 `/api/agents/{name}/chat/...`。
- **外部契约**：统一 agent API 与 MCP（`/mcp`、`/sse`、`/messages/`）URL、成功响应形状与状态码语义不变；旧聊天/简历兼容端点删除；REST 错误体改为 FastAPI 标准 `detail` 结构，MCP 传输层错误保持 JSON-RPC 形状。
