# Design

## Context

当前四个 Python 服务都是 Flask 同步 WSGI 应用，但 `hub-server` 已在 `asgi.py` 中用 Starlette 承载 MCP，并通过 `a2wsgi` 把 Flask 作为兜底挂载；`tool-bridge/pool.py` 已经为了在同步 Flask 中调用异步 MCP SDK 而维护一个后台事件循环线程。这些过渡结构说明项目已经具备 ASGI 与异步的运行基础，只是被 Flask 限制在同步边界内。

约束（见 proposal.md 与 specs）：

- `gateway` 的 `/api`、`/mcp`、`/sse`、`/messages/` 路由契约不能变，四个服务的 URL 与成功响应形状保持不变。
- 数据库表结构由 Alembic 管理，本次迁移 MUST NOT 产生 DDL 变化，也不需要数据迁移。
- 数据库连接串统一为 `postgresql+asyncpg://`；各服务环境变量名保持不变，compose、文档与测试同步更新。
- 业务规则（agent 循环、知识库、技能、MCP 工具契约、沙箱隔离）不在本次范围内改变。
- 现有 49 个测试模块是主要回归资产，迁移后必须保持同等覆盖。

## Goals / Non-Goals

**Goals:**

- 四个服务统一为 FastAPI + ASGI 应用，移除 Flask、Flask-SQLAlchemy、Flask-Cors、WSGI 入口、gunicorn 与 `a2wsgi`。
- 端到端异步：路由、数据库访问、上游 HTTP、LLM 调用、MCP 客户端均使用异步 API；同步第三方库隔离在线程池边界。
- 统一错误契约、鉴权依赖、健康检查与 OpenAPI 暴露规则。
- 保持对外 URL、成功响应形状与业务错误码语义；允许增补错误字段与非 ASCII 字符不再转义。
- 测试体系迁移到 ASGI 客户端，保留每用例独立数据库的隔离方式。

**Non-Goals:**

- 不改数据库表结构、不做数据迁移、不拆服务、不改 `gateway` 路由。
- 不改变 MCP 工具、resources、prompts 的契约与沙箱工具语义。
- 不引入消息队列、任务编排框架或响应流式化（现有 MCP SSE 除外）。
- 不重写业务规则，也不借迁移机会做大规模 API 重设计；规范化仅限请求/响应模型与错误体。

## Decisions

### D1：逐服务全量替换，顺序为 sandbox → tool-bridge → hub-server → agent-runtime

每个服务一次性完成 FastAPI 迁移，不做"新旧路由并存"的长期过渡。顺序按风险和依赖排列：sandbox 与 tool-bridge 路由少、契约窄，用来验证异步数据库与 ASGI 测试模式；hub-server 复用现有 MCP ASGI 经验；agent-runtime 路由最多、业务最重，放最后。

- 备选：新建独立项目（否决——业务代码与测试需复制两份，长期漂移）。
- 备选：逐路由 strangler（否决——与用户选择的全量重写冲突，且双栈期更长）。
- 每个服务独立合并与部署；回滚以镜像版本为单位，不涉及数据库回滚。

### D2：应用工厂 + lifespan + 模块级 ASGI 入口

每个服务保留 `create_app() -> FastAPI` 工厂，测试可注入配置；新增模块级 `app = create_app()` 入口（hub-server 继续用 `asgi.py`），供 uvicorn 加载。启动自检（数据库迁移、JWT 密钥等）放在 lifespan 中，失败抛异常阻止启动。

- 路由按现有模块拆成 `APIRouter`；Blueprint 的 `url_prefix` 直接映射为 `include_router(prefix=...)`。
- 原 `strict_slashes=False` 的路由同时注册带斜杠与不带斜杠两个路径，避免依赖 307 重定向。
- 备选：保留 `wsgi.py` 兼容入口（否决——会继续拖入 Flask 依赖；外部只通过 uvicorn 启动）。

### D3：SQLAlchemy 2.0 异步栈，模型只换基类

- `extensions.py` 改为持有 `create_async_engine`、`async_sessionmaker(expire_on_commit=False)` 与 `class Base(DeclarativeBase)`；模型从 `db.Model` 改为 `Base`，列声明保持 `Mapped` / `mapped_column` 不变。
- 请求级依赖 `get_session()` 产出 `AsyncSession`，异常时 rollback、结束时 close；业务函数现有的显式 `commit()` 保留，避免改变提交边界。
- 非请求上下文（MCP handler、kb_worker、后台任务）通过 session factory 的 `async with` 获取会话。
- 禁止隐式懒加载：查询时按需使用 `selectinload` / `joinedload`，或在同一会话内显式加载；利用 `expire_on_commit=False` 保持提交后属性可读。
- Alembic 改为 async env，使用 asyncpg 执行迁移；连接串统一为 `postgresql+asyncpg://`，不再做驱动名规范化。
- 备选：保留同步 SQLAlchemy、异步路由用线程池执行（否决——用户要求全面异步，且会保留两套执行模型）。
- 备选：SQLModel（否决——会改动模型声明方式，且与现有 Alembic 元数据无收益）。

### D4：MCP 原生挂在 FastAPI 上，移除 Flask app context

- `hub-server` 用 FastAPI 承载 `/api` 与 `/health`，MCP SDK 的 ASGI 应用继续处理 `/mcp`、`/sse`、`/messages/`；FastAPI lifespan 中显式启动/关闭 MCP 的 session manager，并组合双方 lifespan（Starlette `Mount` 不会自动运行子应用 lifespan）。
- MCP 鉴权仍在 ASGI 层完成，把用户写入 `scope["state"]`；handler 通过 ContextVar 或显式参数取得用户，不再进入 Flask app context。
- tools/resources/prompts handler 改为 async 函数，直接调用异步业务函数与异步数据库会话；只有确实同步的工作（bcrypt、文件解析）才进入线程池。
- 删除旧 Flask `/mcp` blueprint 与 `mcp_endpoint.py`；MCP 兼容测试改为针对 ASGI 应用。
- 备选：MCP 独立进程（否决——增加部署单元与网络跳数，收益不足）。

### D5：鉴权改为 FastAPI 依赖

- 使用 `HTTPBearer(auto_error=False)` 解析令牌，`get_current_user` 依赖完成验签与用户加载，并写入 `request.state.user`；需要登录的路由声明依赖，公开路由显式不声明。
- 缺失/无效令牌返回 401 + `WWW-Authenticate: Bearer`；agent-runtime 向 Hub Server 校验令牌时，Hub Server 非 401 的故障映射为 502 `auth_unavailable`，不把用户踢下线。
- 备选：继续用全局 `before_request` 风格中间件（否决——难以按路由声明鉴权，也不利于测试注入）。

### D6：统一错误契约与序列化

- REST 业务错误统一 `raise HTTPException(status_code=..., detail={"code": "...", "message": "..."})`，由 FastAPI 默认处理器输出 `{"detail": {"code": "...", "message": "..."}}`；不定义自定义错误信封。
- 请求体与查询参数用 Pydantic 模型校验，校验失败保留 FastAPI 默认 422 `{"detail": [{"loc", "msg", "type"}]}`，不覆盖 `RequestValidationError`。只有能力规范明确要求 400 的端点才在业务层显式抛 `HTTPException(400, detail={"code": "invalid_request", "message": ...})`。
- 异常处理器只补两类：未捕获异常 → 500 `{"detail": {"code": "internal_error", "message": "服务器内部错误"}}`；保留 401 的 `WWW-Authenticate: Bearer`。
- 保留各能力已规定的业务错误码与状态码（如 `session_busy`、`embedding_not_configured`、401/404/409/502），只改变外层结构。
- MCP 传输层错误保持 JSON-RPC `error` 形状，不套用 REST 的 `detail`。
- 请求体与查询参数用 Pydantic 模型校验；响应仍以显式 dict/模型构造，保证成功响应字段与现状一致。
- JSON 统一 `ensure_ascii=False`（中文直接输出）；前端与 MCP 客户端不受影响。
- `web-console/src/api.js` 的 `toApiError` 改为解析 `detail` 字符串、`detail` 对象与 422 数组，并保留旧 `{error, message}` 兜底以覆盖滚动迁移期。
- 备选：自定义 `{error, message}` 信封（否决——用户明确要求统一为 FastAPI 标准错误处理）。

### D7：同步第三方库的异步边界

- sandbox：Docker SDK 是同步的，所有容器操作通过 `run_in_threadpool` 执行；FastAPI 路由保持 async，工作区工具的执行结果形状不变。
- agent-runtime：LLM 调用改用 `AsyncOpenAI` 或 litellm 的 `acompletion`；`requests` 全部替换为共享的 `httpx.AsyncClient`（应用 lifespan 创建/关闭）；`deepseek.py`、`mcp_tools.py`、`config_forward_proxy.py`、`framework/tools.py` 同步客户端同步改造。
- bcrypt 哈希与文档解析（pypdf/docx/xlsx 等 CPU 或同步 IO 工作）通过 `run_in_threadpool` 执行。
- tool-bridge：删除后台事件循环与 `run_coroutine_threadsafe` 桥接，MCP 会话池改为原生 async，使用 `asyncio.Lock` 保护池状态；CLI 入口用 `asyncio.run` 调用异步实现。
- kb_worker 改为异步 `main()`：`asyncio.run` + 异步会话工厂，任务领取与文档处理全链路 async。
- 备选：保留同步业务层、只在路由层 async（否决——会把线程池变成事实上的执行模型，无法获得真正异步收益）。

### D8：测试迁移策略

- `pytest-asyncio` 采用 auto 模式；`client` 夹具改为 `httpx.AsyncClient(transport=ASGITransport(app=...))`，断言从 `get_json()` / `response.data` 改为 `response.json()` / `response.content`。
- 数据库夹具保持"每用例建库 → Alembic 升级 → 删库"；建库/删库与 Alembic 升级改用 asyncpg/异步 Alembic，测试本身就是异步上下文。
- `live_server` 夹具改用线程内 `uvicorn.Server`（或等价的 ASGI 子进程），供 tool-bridge 通过真实网络调用 hub-server 的 MCP。
- 测试文件名与断言语义尽量保持不变，便于对照迁移前后覆盖率；涉及 `app.test_client()` 的写法统一替换。
- 备选：FastAPI `TestClient` 同步封装（否决——它会在后台运行事件循环，掩盖阻塞问题，无法验证异步正确性）。

### D9：依赖与部署

- 依赖替换：移除 `Flask`、`Flask-SQLAlchemy`、`Flask-Cors`、`gunicorn`、`a2wsgi`、`psycopg`（运行时）；新增 `fastapi`、`uvicorn[standard]`、`sqlalchemy[asyncio]`、`asyncpg`、`httpx`。保留 `mcp`、`alembic`、`PyJWT`、`bcrypt`、`cryptography` 等业务依赖。
- Starlette 版本交给 FastAPI 约束，不再单独钉死；`mcp` SDK 与 FastAPI 的 Starlette 兼容性在第一个服务迁移时验证。
- 四个 Dockerfile 的 `CMD` 改为 `uvicorn <module>:app --host 0.0.0.0 --port 8000`，worker 数按服务压测结果配置；sandbox 的文档路由关闭。
- compose 的健康检查与依赖关系不变；数据库连接串统一改为 `postgresql+asyncpg://`，不再保留 psycopg 写法兼容。

### D10：移除历史兼容层与旧接口

维护成本优先于兼容性。除对外统一 agent API 与 MCP 协议外，不再保留双路径：

- **旧 REST 端点**：删除 `/api/chat`、`/api/resume/chat` 及其 `messages` / `model-config` 重复路由；聊天与简历页统一走 `/api/agents/{name}/chat/...`。`/api/resume/list`、`/api/resume/{id}` 属于简历 CRUD，保留。
- **内部包装**：删除 `chat_agent.py`、`resume_agent.py`、`_SessionGateway`、`provider="compat"`、同步 callable / executor 兼容、`extensions.db` 别名。
- **可选路径**：删除 `AGENT_MCP_DIRECT`（fastmcp 直连）与 `MCP_PATH`（固定 `/mcp`），只保留经 Tool Bridge 的工具来源。
- **部署兼容**：删除 URL 驱动名规范化与 Tool Bridge 旧凭据文件迁移；compose 与文档直接使用 `postgresql+asyncpg://`。
- **数据兼容**：Alembic 迁移历史与 `model_configs.provider` 的历史行推导属于数据安全，不在本次删除范围。
- 备选：先标记 deprecated 过渡一轮（否决——用户明确要求现在就删，避免继续双路径维护）。

## Risks / Trade-offs

- [异步懒加载抛 `MissingGreenlet`] → 查询统一显式 eager loading；对模型关系访问做代码审查；保留现有集成测试覆盖。
- [事务边界变化导致部分提交] → `get_session` 依赖负责异常回滚，业务层保留原 commit 位置；逐端点审计写路径，并补回滚测试。
- [事件循环被同步调用阻塞] → 同步库统一走线程池；用并发压测对比迁移前后 P95 延迟。
- [MCP lifespan 与 Mount 组合出错导致 SSE 无法工作] → 在 hub-server 迁移时先写 `/mcp` 与 `/sse` 的端到端测试，再替换实现。
- [49 个测试模块机械改写引入语义漂移] → 保留测试名称与断言意图，逐个服务迁移时按模块核对；CI 必须全绿才合并。
- [405/307/OPTIONS 等边缘行为与 Flask 不一致] → 为带斜杠路由与 CORS 预检补契约测试；前端联调覆盖。
- [一次性全量替换放大回归面] → 服务级灰度：每个服务独立镜像与合并，出问题按镜像回滚；数据库无 DDL 变化，回滚无数据风险。
- [OpenAPI 文档暴露内部信息] → sandbox 关闭文档路由；其余服务文档只读，不包含密钥。

## Migration Plan

1. **sandbox**：FastAPI 化 2 条路由 + Docker 线程池边界，更新 Dockerfile 与测试，验证工作区工具契约。
2. **tool-bridge**：FastAPI 化 4 条路由，MCP 池转原生 async，删除后台事件循环；用 hub-server 现有实现做联调。
3. **hub-server**：FastAPI 化 `/api`，MCP SDK 原生挂载，异步数据库；更新 `asgi.py`、Dockerfile、迁移服务；验证 `/mcp`、`/sse` 与 `gateway` 代理。
4. **agent-runtime**：FastAPI 化全部路由与错误处理，异步数据库、LLM、上游 HTTP；kb_worker 异步化；更新 Dockerfile 与 compose。
5. **收尾**：删除 Flask 相关依赖与入口，更新 README、架构图与 `pyproject.toml`，跑 `ruff`、`mypy`、全量测试与 compose 冒烟。

回滚策略：每个服务保留上一版本镜像标签；本次不产生数据库迁移，回滚只需切回旧镜像。若单个服务未通过验收，不阻塞其他已完成服务的发布。

## Open Questions

- 各服务 uvicorn worker 数：先沿用现网并发量（hub-server 4、tool-bridge/agent-runtime 2）压测后再定。
- 生产环境是否对 `/docs` 加访问限制：文档路由默认开启，若安全评审要求再在 gateway 层限制。
- 共享 `httpx.AsyncClient` 的连接池与超时参数是否需要按上游分别调优：先使用现有超时值，压测后调整。
