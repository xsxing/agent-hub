# Tasks

## 1. 迁移准备与通用测试基建

- [x] 1.1 在根 `pyproject.toml` 的 dev 依赖中加入 `pytest-asyncio` 与 `httpx`，配置 `asyncio_mode = "auto"`（`pytest.ini` 或 `pyproject.toml`）；运行 `uv sync` 与 `uv run pytest --collect-only -q`，确认依赖安装且现有用例可被收集
- [x] 1.2 新增 `tests/asgi_utils.py`：提供异步 `httpx.AsyncClient(ASGITransport)` 构造器、异步 Alembic 升级辅助与 uvicorn 线程服务器辅助；用一个最小 FastAPI 探针用例验证三种辅助均可用并通过
- [x] 1.3 在 `docs/` 新增《异步服务迁移约定》，记录统一错误体、请求级会话、线程池边界与测试写法；验证文档中的示例命令可执行且被 README 链接

## 2. sandbox 服务迁移

- [x] 2.1 将 `sandbox/service.py` 改为 `create_app() -> FastAPI`：保留 `/health` 与 `/v1/tools/{tool}`、`X-Sandbox-Token` 校验、现有 200/400/401 语义与 `{ok, text, data}` 响应；关闭 `/docs`、`/openapi.json`；验证 `tests/test_sandbox_service.py` 改写后通过
- [x] 2.2 用 `run_in_threadpool` 包裹 `DockerSandboxManager` 的同步调用，确保路由为 async；新增并发探针用例，验证一个慢工具调用期间 `/health` 仍能及时返回
- [x] 2.3 将 `sandbox` 启动入口改为 uvicorn（`python -m sandbox.service` 内部调用 `uvicorn.run` 或 Dockerfile 直接 `uvicorn sandbox.service:app`）；运行 `uv run python -m sandbox.service` 后 `curl /health` 返回 200
- [x] 2.4 更新 `sandbox/Dockerfile` 的 `CMD`/`EXPOSE` 与 compose 健康检查；执行 `docker build -f sandbox/Dockerfile .` 成功，并在 compose 中确认 sandbox 健康
- [x] 2.5 更新 sandbox 相关文档（README 架构说明、内部 API 注释），验证不再出现 Flask/WSGI 描述

## 3. tool-bridge 服务迁移

- [x] 3.1 将 `tool_bridge/app.py` 改为 FastAPI：4 条路由、Bearer 依赖、`HTTPException` 结构化 `detail` 错误处理；保留成功响应形状与 401/502 语义；验证改写后的 `tests/test_tool_bridge_credentials.py` 通过
- [x] 3.2 将 `tool_bridge/pool.py` 改为原生 async 会话池，删除后台事件循环线程与 `run_coroutine_threadsafe` 桥接，用 `asyncio.Lock` 保护池状态；验证 `tests/test_mcp_pool.py` 全部通过且无新增线程
- [x] 3.3 将 `client.py`、`config_forward.py` 的 HTTP 调用改为 `httpx.AsyncClient`，`call.py` 的 CLI 用 `asyncio.run` 调用异步实现；验证工具列表/调用与模型配置转发用例通过
- [x] 3.4 更新 `tool-bridge/Dockerfile` 为 uvicorn 启动；执行 `docker build` 成功，compose 中 tool-bridge 健康检查通过
- [x] 3.5 更新 tool-bridge 文档与模块注释，验证不再提到 Flask/同步桥接

## 4. hub-server 服务迁移

- [x] 4.1 将 `extensions.py`、`models.py` 改为 `DeclarativeBase` + `create_async_engine` + `async_sessionmaker`，新增 `postgresql+psycopg://` → `postgresql+asyncpg://` 的 URL 规范化；验证 `tests` 中的模型/存储用例通过
- [x] 4.2 将 `hub_server/alembic/env.py` 改为异步迁移并复用 URL 规范化；对测试库执行 `alembic upgrade head` 后运行 `alembic check`，确认无 schema 漂移
- [x] 4.3 重写 `auth.py` 与 `admin.py` 为 `APIRouter` + 异步会话 + `get_current_user` 依赖，保留 401/403 语义与密码哈希不泄露；验证 `tests/test_auth.py`、`tests/test_admin_users.py` 通过
- [x] 4.4 重写 `model_config.py`、`model_config_admin.py` 为异步路由，网络请求改用共享 `httpx.AsyncClient`，保留脱敏与供应商错误语义；验证 `tests/test_model_provider_presets.py` 与模型配置用例通过
- [x] 4.5 将 `orders.py`、`resumes.py`、`tools.py` 的工具函数改为 async，并直接使用异步会话；验证 `tests/test_tools.py`、`tests/test_resumes.py` 通过
- [x] 4.6 重写 `app.py`：FastAPI 工厂、lifespan 启动自检、`HTTPException` 结构化 `detail` 与兜底 500、`/health`、CORS 与 OpenAPI 配置；验证 `create_app()` 可导入且启动自检在未迁移库上按预期失败
- [x] 4.7 将 `mcp_app.py` 迁移为 FastAPI 原生挂载：组合 MCP session manager lifespan、ASGI 鉴权写入 `scope["state"]`、tools/resources/prompts 改为 async；删除 Flask 版 `mcp_endpoint.py`；验证 `tests/test_mcp_endpoint.py`、`tests/test_integration.py` 改写后通过
- [x] 4.8 新增 `/mcp` 与 `/sse` 的端到端测试（初始化、tools/list、tools/call、鉴权 401），验证两种传输均可用
- [x] 4.9 将 `tests/conftest.py` 的 hub 夹具（`app`、`client`、`live_server`、数据库夹具）改为异步实现，保留每用例独立库；验证所有 hub-server 用例通过
- [x] 4.10 更新 `hub-server/Dockerfile` 与 compose（uvicorn、迁移命令、健康检查），构建镜像并在 compose 中确认 hub-server 健康
- [x] 4.11 更新 hub-server 的 README/架构文档与 MCP 说明，验证不再出现 Flask/a2wsgi/WSGI 描述

## 5. agent-runtime 服务迁移

- [x] 5.1 将 `extensions.py`、`models.py` 改为异步 Base/引擎/会话工厂，`alembic/env.py` 改为异步迁移并复用 URL 规范化；验证 `alembic upgrade head` + `alembic check` 无 schema 漂移
- [x] 5.2 将 `history.py` 与 `framework/persistence.py` 的存储函数改为 async，保留提交边界与单会话互斥语义；验证 `tests/test_agent_history.py`、`tests/test_agent_framework_config.py` 通过
- [x] 5.3 将 `deepseek.py`、`framework/llm.py`、`model_config.py` 的模型调用改为 `AsyncOpenAI`/litellm `acompletion`，保留 auth/network/api 错误分类与 401/502 映射；验证 `tests/test_agent_deepseek.py`、`tests/test_agent_framework_llm.py` 通过
- [x] 5.4 将 `mcp_tools.py`、`config_forward_proxy.py`、`framework/tools.py`、`app.verify_user` 的 `requests` 改为共享 `httpx.AsyncClient`，保留超时与错误分类；验证 `tests/test_agent_framework_tools_remote.py`、`tests/test_agent_model_config.py` 通过
- [x] 5.5 将 `framework/agent.py`、`framework/orchestration.py`、`framework/workspace.py` 的运行时循环改为 async，工作区工具经 `httpx.AsyncClient` 调用 sandbox；验证 `tests/test_agent_framework_runtime.py`、`tests/test_agent_workspace*.py` 通过
- [x] 5.6 将 `knowledge/service.py`、`knowledge/api.py`、`skills/service.py`、`skills/api.py` 改为异步会话与 `APIRouter`，保留错误码与文件下载路径参数语义；验证 `tests/test_knowledge_api.py`、`tests/test_skills_package.py` 通过
- [x] 5.7 将 `app.py` 改为 FastAPI 工厂：Bearer 依赖、CORS、`HTTPException` 结构化 `detail`、413 映射、lifespan 自检与共享 HTTP 客户端；迁移 `/api/agents/{name}/chat/...`、简历 CRUD、knowledge/skills 路由，不再实现旧 `/api/chat` / `/api/resume/chat`；验证对应 API 用例通过
- [x] 5.8 将 `kb_worker.py` 改为异步 `main()`（`asyncio.run` + 异步会话工厂），保留任务领取、失败清理与重试语义；验证 worker 相关用例通过
- [x] 5.9 将 `tests/conftest.py` 的 agent 夹具（`agent_app`、`agent_client`、`agent_db`）改为异步，更新全部 agent 测试的请求与断言写法；验证 agent 测试子集全部通过
- [x] 5.10 更新 `agent-runtime/Dockerfile`、compose 的启动命令与 worker 命令，构建镜像并在 compose 中确认 agent-runtime 与 kb-worker 正常启动
- [x] 5.11 更新 agent-runtime 的 README/架构文档，验证路由清单、错误契约与异步边界描述准确

## 6. 收尾与集成验证

- [x] 6.1 全仓搜索并移除残留的 `flask`、`flask_sqlalchemy`、`flask_cors`、`a2wsgi`、`gunicorn` 依赖与导入；验证 `grep -ri` 无命中且 `uv sync` 成功
- [x] 6.2 更新 `deploy/docker-compose.yml` 与各 Dockerfile 的最终启动参数、健康检查与迁移服务；执行 `docker compose config` 无错误，整套 `docker compose up` 后四个服务均健康
- [x] 6.3 更新根 README 与技术文档中的框架描述、架构图、目录说明与启动命令，验证文档命令与实际行为一致
- [x] 6.4 运行 `uv run ruff check .`、`uv run mypy` 与 `uv run pytest -q`，三者全部通过
- [x] 6.5 通过 gateway 做冒烟：注册/登录、`/api/agents/chat/chat`、`/api/agents`、MCP 初始化与 `tools/call`、工作区工具调用；记录响应与状态码符合既有契约
- [x] 6.6 对迁移前后做并发压测对比（至少覆盖 hub-server `/health` 与 agent-runtime 一个只读接口），记录 P95 无显著回退并写入迁移说明
- [x] 6.7 更新 `web-console/src/api.js` 的 `toApiError`：解析 `detail` 字符串、`detail` 对象（`code`/`message`）与 422 数组；运行 `npm run build`（或项目既有构建命令）并验证错误提示与 `embedding_not_configured` 分支正常

## 7. 移除历史兼容层

- [x] 7.1 删除 agent-runtime 的旧接口与内部包装：`/api/chat`、`/api/resume/chat` 及其 `messages`/`model-config` 路由、`chat_agent.py`、`resume_agent.py`、`_SessionGateway`、`provider="compat"`、同步 callable/executor 兼容、`extensions.db` 别名；验证旧路径返回 404、统一 agent 路由测试通过
- [x] 7.2 删除 `AGENT_MCP_DIRECT`：config 字段、`FastMcpSource`、环境变量处理与相关测试；验证工具来源只剩经 Tool Bridge 的实现，相关测试通过
- [x] 7.3 删除 `MCP_PATH` 配置，MCP 路径固定 `/mcp`；验证 hub-server 现有 MCP 测试通过
- [x] 7.4 删除 `normalize_database_url` 与 psycopg 连接串兼容，compose、文档、测试统一 `postgresql+asyncpg://`；验证 Alembic 迁移与全量测试通过
- [x] 7.5 删除 tool-bridge 对 `~/.agent_hub_credentials.json` 的自动迁移；验证凭据相关测试通过
- [x] 7.6 web-console 聊天/简历/模型配置 API 切换到 `/api/agents/{name}/chat/...`，删除对旧端点的引用；验证 `npm run build` 通过且页面请求路径无 `/api/chat`、`/api/resume/chat`
- [x] 7.7 全仓搜索兼容层残留（`compat`、`legacy`、旧端点、`psycopg://`、`AGENT_MCP_DIRECT`、`MCP_PATH`），确认无运行时引用；全量 `uv run pytest -q` 通过

## Workflow follow-up

- 实现完成并通过评审后，按 OpenSpec 流程归档本 change。
- 归档后复核 `service-runtime` 主规范与 `agent-runtime` 的增量是否正确合并。
