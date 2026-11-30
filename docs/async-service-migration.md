# 异步服务迁移约定

本文件记录四个 Python 服务从 Flask 迁移到 FastAPI/ASGI 后的统一约定。新增服务或新路由时按这里的规则实现，避免各服务行为分叉。

## 1. 应用入口

- 每个服务提供 `create_app() -> FastAPI` 工厂，测试可注入依赖。
- 模块级入口供 uvicorn 加载：
  - hub-server：`hub_server.asgi:app`
  - tool-bridge：`tool_bridge.app:app`
  - agent-runtime：`agent_runtime.app:app`
  - sandbox：`sandbox.service:app`
- 启动自检（数据库迁移、密钥长度等）放在 `lifespan` 中，失败必须阻止启动。
- 本地启动示例（迁移完成后可用）：

```bash
uv run uvicorn hub_server.asgi:app --host 127.0.0.1 --port 8001
```

## 2. 统一错误体（FastAPI 标准）

REST 业务错误统一用 `HTTPException` 抛出，`detail` 为结构化对象：

```python
raise HTTPException(
    status_code=409,
    detail={"code": "session_busy", "message": "该会话已有运行中的任务"},
)
```

响应：

```json
{"detail": {"code": "session_busy", "message": "该会话已有运行中的任务"}}
```

- `detail.code`：稳定的机器可读错误码，已有能力规定的错误码（如 `session_busy`、`embedding_not_configured`）保持不变。
- `detail.message`：面向用户的中文说明。
- 请求参数校验失败保留 FastAPI 默认 422：

```json
{"detail": [{"loc": ["body", "message"], "msg": "Field required", "type": "missing"}]}
```

- 能力规范明确要求 400 的端点保持 400，并显式抛 `HTTPException(400, detail={"code": "invalid_request", "message": "..."})`。
- 状态码语义不变：未认证 401、无权限 403、不存在 404、冲突 409、上游不可用 502；401 仍带 `WWW-Authenticate: Bearer`。
- MCP 传输层错误保持 JSON-RPC `error` 形状，不使用 `detail`。
- 错误响应与日志不得包含令牌、API Key 或密码哈希。

实现方式：不定义自定义错误信封；只注册未捕获异常处理器（500 `internal_error`）。前端 `web-console/src/api.js` 负责解析 `detail` 字符串/对象/422 数组。

## 3. 请求级数据库会话

- 使用 SQLAlchemy 2.0 异步栈：`create_async_engine` + `async_sessionmaker(expire_on_commit=False)`。
- 路由通过依赖获取 `AsyncSession`：

```python
async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
```

- 业务函数保留原有的显式 `commit()`，不改变提交边界。
- 非请求上下文（MCP handler、后台 worker）使用 `async with SessionLocal() as session`。
- 禁止隐式懒加载：查询时显式 `selectinload` / `joinedload`，或在会话内完成加载。
- 数据库连接串统一使用 `postgresql+asyncpg://`，不再做驱动名兼容转换。

## 4. 同步库的线程池边界

以下同步工作在 async 路由中必须通过 `starlette.concurrency.run_in_threadpool` 执行：

- bcrypt 密码哈希；
- Docker SDK 调用（sandbox）；
- pypdf / python-docx / openpyxl 等文档解析；
- 其他没有异步 API 的第三方库。

LLM 与上游 HTTP 不允许用线程池包裹同步客户端，必须使用 `AsyncOpenAI`、litellm `acompletion` 或共享的 `httpx.AsyncClient`。

## 5. 鉴权

- 使用 `HTTPBearer(auto_error=False)` + `get_current_user` 依赖，把用户写入 `request.state.user`。
- 需要登录的路由显式声明依赖；公开路由（`/health`）不声明。
- 缺失或无效令牌返回 401 + `WWW-Authenticate: Bearer`。
- agent-runtime 向 Hub Server 校验令牌时，Hub Server 非 401 的故障映射为 502 `auth_unavailable`。

## 6. 测试写法

`tests/asgi_utils.py` 提供三种辅助：

```python
from tests.asgi_utils import alembic_upgrade_async, async_client, live_server


async def test_health(app):
    async with async_client(app) as client:
        response = await client.get("/health")
    assert response.json() == {"status": "ok"}
```

- 进程内请求：`async_client(app)`。
- 需要真实网络端口（如 MCP 集成测试）：`async with live_server(app) as base_url:`。
- 迁移测试库：`await alembic_upgrade_async(url, "hub-server/hub_server/alembic.ini")`。
- pytest 已配置 `asyncio_mode = auto`，async 测试无需额外标记。
- 每个用例仍使用独立数据库：建库 → 迁移 → 用例 → 删除。

验证辅助本身可用：

```bash
uv run pytest tests/test_asgi_utils.py -q
```

## 7. 性能观测

迁移前后在本机对 `/health` 做了对比（同一台机器、同一 PostgreSQL，100 次预热 + 500 次请求，并发 20）：

| 服务 | 迁移前 | 迁移后 |
|---|---|---|
| hub-server | p50 8.58ms / p95 31.03ms（原 ASGI） | p50 8.51ms / p95 32.47ms |
| agent-runtime | p50 7.39ms / p95 7.98ms（gunicorn WSGI） | p50 8.56ms / p95 34.82ms |

- hub-server 迁移前就是 ASGI（Starlette + a2wsgi），迁移前后基本持平。
- agent-runtime 从 gunicorn WSGI 切到 uvicorn ASGI 后，p50 增加约 1ms，p95 进入约 30ms 的 ASGI 尾部区间——与 hub-server 原本的 ASGI 基线一致；这是本机 uvicorn/ASGI 的调度特征，不是业务回归。
- 生产环境按服务配置多个 uvicorn worker 后，尾部延迟会随 worker 数摊薄；如需进一步压低，可评估 `uvicorn[standard]`（uvloop/httptools）或把健康检查放到独立进程。

## 8. 测试分工

- 本机：全量测试、构建、网关与浏览器联调。
- 远端测试机：只跑知识库相关用例（`tests/test_knowledge_*`），避免远端 Docker/沙箱与 embedding 配置差异干扰其他测试。
- 浏览器 MCP 使用 3000 端口：`deploy/docker-compose.browser.yml` 把 gateway 额外发布到 `127.0.0.1:3000`。
