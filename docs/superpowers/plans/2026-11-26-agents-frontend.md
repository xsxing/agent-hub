# agent-hub Agent 服务与 Vue 前端 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为 agent-hub 增加 DeepSeek 驱动的 agent 服务（日常聊天 + 简历生成）、Hub Server的简历 MCP 工具、以及 Vue 3 前端界面。

**Architecture:** 单一仓库 `/mnt/d/work/agent-hub`，内含四个子项目：`hub-server/`（Hub Server，MCP 服务端）、`tool-bridge/`（Tool Bridge，REST 调用方）、`agent-runtime/`（Agent Runtime，Flask，端口 8003）、`web-console/`（Vue 3 + Vite）。agent 服务透传 JWT 给Hub Server `/api/auth/me` 鉴权，直连 DeepSeek API（openai 兼容协议），通过Tool Bridge REST 间接调 MCP 工具；会话历史存自己的 PostgreSQL 库。Hub Server新增 `resumes.py` 四个简历工具；存储全部用 PostgreSQL（Flask-SQLAlchemy ORM + Alembic），整套应用由 Docker Compose 部署（nginx 为唯一入口）。

**Tech Stack:** Flask、PostgreSQL（Flask-SQLAlchemy 3.1 / SQLAlchemy 2.1 + Alembic，驱动 psycopg 3）、uv（依赖管理）、Docker Compose + nginx、openai SDK（DeepSeek 兼容层）、requests；Vue 3 `<script setup>`、Vite、vue-router、Pinia、marked、DOMPurify。

**Spec:** `docs/superpowers/specs/2026-11-26-agents-frontend-design.md`

## Global Constraints

- Python 3.11+，风格与现有 hub_server/tool_bridge 一致（中文 docstring、create_app 工厂模式）。
- DeepSeek：`base_url=https://api.deepseek.com`，模型 `deepseek-chat`，`DEEPSEEK_API_KEY` 环境变量，未配置时启动 fail fast。
- Agent Runtime调工具必须走Tool Bridge REST `/api/tools/<name>/call`，不直连Hub Server /mcp。
- 环境变量：`TOOL_BRIDGE_URL`（默认 `http://127.0.0.1:8002`）、`HUB_SERVER_URL`（默认 `http://127.0.0.1:8001`）。
- （2026-11-27 修订）数据库全部用 PostgreSQL（镜像 `postgres:17`，由 compose 的 `db` 服务提供；驱动 psycopg 3）。两个库：`agent_hub_hub_server` 给Hub Server，`agent_hub_agent_runtime` 给Agent Runtime。连接串用 SQLAlchemy 格式：Hub Server `HUB_SERVER_DATABASE_URL`（默认 `postgresql+psycopg://agent_hub:agent_hub_dev@127.0.0.1:5432/agent_hub_hub_server`），Agent Runtime `AGENT_RUNTIME_DATABASE_URL`（默认 `postgresql+psycopg://agent_hub:agent_hub_dev@127.0.0.1:5432/agent_hub_agent_runtime`）。
- （2026-11-27 修订）仓库布局：`/mnt/d/work/agent-hub` 是单一 git 仓库，内含四个子项目 `hub-server/`（Hub Server，包 `hub_server`）、`tool-bridge/`（Tool Bridge，包 `tool_bridge`）、`agent-runtime/`（Agent Runtime，包 `agent_runtime`）、`web-console/`（Vue 前端），以及 `deploy/`（`docker-compose.yml`、`.env.example`、postgres 初始化脚本）、`tests/`（全部测试，含跨服务集成测试）、`docs/`。每个后端子项目自带 `pyproject.toml`（uv workspace 成员）与 Dockerfile，可独立构建。下文路径均相对仓库根。
- （2026-11-27 修订）部署：`deploy/docker-compose.yml` 统一管理 `db`、`migrate-hub-server`、`migrate-agent-runtime`、`hub-server`、`tool-bridge`、`agent-runtime`、`gateway`；`gateway`（nginx，8080）是唯一入口，三个后端服务只在容器网络内可达、不向宿主机开放端口；前端镜像由 `gateway/Dockerfile` + `gateway/nginx/default.conf.template` 构建。密钥放 `deploy/.env`（不入库）。下文的 `docker compose …` 命令均在 `deploy/` 目录下执行。
- agent 服务端口 8003；前端 dev 端口 5173。
- 错误约定：无/失效令牌 401；Hub Server/Tool Bridge不可达 502；DeepSeek 失败 502 `{"error": "llm_unavailable"}`。
- 会话归属用户，A 用户访问 B 用户的会话/简历返回 404（不泄漏存在性）。
- 所有新代码的测试不发真实网络请求（DeepSeek 与Hub Server/Tool Bridge全部 mock 或用 test_client/live_server fixture）。
- （2026-11-27 修订）测试需要一个可达的 PostgreSQL（先 `cd deploy && docker compose up -d db`）：conftest 为每个用例新建独立数据库、用 Alembic 迁移到 head，结束时删除，不共用状态。
- （2026-11-27 修订）前端请求一律用相对路径（同源），不写死主机和端口——dev 走 vite 代理，部署走 nginx 反向代理，两者规则相同。
- 老项目接口不变：Hub Server的 HTTP / MCP 接口与行为不变。Task 0 只换存储实现（db.py / auth.py / orders.py 等）并引入 Alembic，Task 1 起只加 `hub-server/hub_server/resumes.py`、一条新增的 Alembic 迁移、app.py 一行 import。
- （2026-11-27 修订）ORM 与迁移：应用代码一律用 Flask-SQLAlchemy（`db = SQLAlchemy()`，模型继承 `db.Model`，会话用 `db.session`，用 `db.init_app(app)` 初始化；底层 SQLAlchemy 2.1），不写原生 SQL（不出现 `text()` / `exec_driver_sql()` / 手写 SQL 字符串；唯一例外是测试基础设施里建库/删库，Core 没有对应 API）。表结构由 Alembic 管理：`hub-server/hub_server/alembic.ini` + `alembic/`、`agent-runtime/agent_runtime/alembic.ini` + `alembic/` 各管各的库，`env.py` 导入 `db` 与全部模型模块后 `target_metadata = db.metadata`，迁移用 `alembic revision --autogenerate` 生成后人工检查。应用启动时不再建表，只检查 `alembic_version` 表存在，否则报错退出。仓库里不得残留 SQLite（代码、测试、README）。
- （2026-11-27 修订）依赖用 uv 管理（uv workspace）：仓库根 `pyproject.toml` 定义 workspace 成员与 `dev` 依赖组，`uv.lock` 锁定全部版本；每个子项目自己的 `pyproject.toml` 声明依赖，不再有 requirements*.txt。开发环境 `uv sync`；容器镜像用各子项目目录下由 `uv.lock` 导出的 `requirements.txt` 安装（`pip install --require-hashes -r requirements.txt`，镜像里不装 uv）——该文件由 `scripts/requirements.sh` 一键导出、带精确版本与哈希、不手改，依赖一变就重新导出并一起提交。已验证的版本组合（2026-11-27 实测，Python 3.14 + PostgreSQL 17）：
  Flask 3.1.3、Flask-SQLAlchemy 3.1.1、SQLAlchemy 2.1.9、alembic 1.20.1、psycopg 3.3.9。命令一律在 uv 环境里执行：`uv run pytest …`、`uv run alembic …`、`uv run python …`（下文的 `python` / `pytest` / `alembic` 均指它们）。

## Review Focus

前端/联调阶段人工验收时最可能踩的坑（后端对应行为已在各任务测试覆盖）：

1. 前端拿 401 后无限跳登录页（refresh 也失败时应清 token 落地登录页，不循环）。
2. Markdown 预览被 LLM 输出注入脚本（DOMPurify 必须生效，见 Task 10 测试）。
3. 会话串号：登录用户 A 刷新后看到 B 的历史（Task 7 测 user 隔离）。
4. DeepSeek 返回的 tool_calls 参数是 JSON 字符串需二次解析（Task 6 测）。
5. 简历标题重复时 UNIQUE 约束裸炸 500（Task 1 测幂等更新）。

---

### Task 0: Hub Server数据层迁移到 PostgreSQL + Flask-SQLAlchemy + Alembic + db 容器

**Files:**
- Create: `hub-server/hub_server/extensions.py`（`db = SQLAlchemy(...)` 实例）、`hub-server/hub_server/models.py`（`User` / `RefreshToken` / `Order` 三个模型）
- Delete: `hub-server/hub_server/db.py`（引擎与会话由 Flask-SQLAlchemy 接管）
- Modify: `hub-server/hub_server/app.py`（数据库配置、`db.init_app(app)`、启动自检）、`auth.py`、`orders.py`、`tools.py`（都在同一个包内；`tool_bridge` 不涉及数据库，不动）
- Modify: `hub-server/pyproject.toml`（依赖加 `Flask-SQLAlchemy==3.1.1`、`psycopg[binary]==3.3.9`、`alembic==1.20.1`，然后 `uv lock`）、`uv.lock`、`tests/conftest.py`、`.gitignore`、`README.md`
- Create: `scripts/requirements.sh`（从 `uv.lock` 导出各后端子项目的 `requirements.txt`）、`hub-server/requirements.txt`、`tool-bridge/requirements.txt`（导出产物，只给 Docker 构建用）
- Create: `hub-server/hub_server/alembic.ini`、`hub-server/hub_server/alembic/env.py`、`alembic/script.py.mako`、`alembic/versions/<rev>_init_schema.py`（autogenerate 生成后检查的初始迁移：users / refresh_tokens / orders）
- Create: `deploy/docker-compose.yml`（本任务只含 `db` 服务与命名卷，带 healthcheck）、`deploy/postgres/init/01-create-agent-db.sql`、`deploy/.env.example`
- Test: 现有 38 个用例原样通过（只允许改 `tests/conftest.py`，不改任何测试用例）

**Interfaces:**
- Consumes: PostgreSQL 实例（`docker compose up -d db`，`postgres:17`，`127.0.0.1:5432`）。
- Produces:
  - `extensions.py`：`db = SQLAlchemy(session_options={"expire_on_commit": False})`——models 与 app 都从这里导入同一个实例。`app.py` 用 `db.init_app(app)` 初始化，每个 app 各有自己的引擎，会话随应用上下文结束自动关闭。
  - `models.py`：`class User(db.Model)`（表 `users`）、`RefreshToken`（表 `refresh_tokens`）、`Order`（表 `orders`）——`__tablename__` 显式写出，列与约束同现状：自增主键 `mapped_column(Identity(always=True), primary_key=True)`（`Identity` 从 `sqlalchemy` 导入），时间列 `mapped_column(DateTime(timezone=True), server_default=func.now())`，`users.username` 唯一，外键保留 `ondelete="CASCADE"`。每个模型提供 `as_dict() -> dict`，供工具结果序列化。
  - **应用代码不写原生 SQL**：查询与写入一律走 SQLAlchemy 2.1 表达式 API（`select()`、`update()`、`delete()`、`db.session.execute()`、`db.session.add()`），不出现 `text()` / `exec_driver_sql()` / 手写 SQL 字符串。
  - 环境变量 `HUB_SERVER_DATABASE_URL`（SQLAlchemy 连接串，默认 `postgresql+psycopg://agent_hub:agent_hub_dev@127.0.0.1:5432/agent_hub_hub_server`），存入 `app.config["SQLALCHEMY_DATABASE_URI"]`；会话时区固定为 UTC（`app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"connect_args": {"options": "-c timezone=utc"}}`）。
  - 启动自检：`create_app` 里连一次数据库，用 `sqlalchemy.inspect(conn).has_table("alembic_version")` 确认已迁移，不存在则抛 `RuntimeError`，中文提示先执行 `alembic -c hub-server/hub_server/alembic.ini upgrade head`。
  - Alembic：`hub-server/hub_server/alembic.ini`（`script_location = %(here)s/alembic`，在仓库根目录或容器内执行均可）；`env.py` 里 `from hub_server.extensions import db` 并导入全部定义模型的模块，`target_metadata = db.metadata`；连接串优先取命令行 `-x url=...`，其次环境变量 `HUB_SERVER_DATABASE_URL`，最后用上面的默认值；迁移用 `alembic -c hub-server/hub_server/alembic.ini revision --autogenerate -m "…"` 生成后人工检查。升级命令（仓库根目录执行）：`alembic -c hub-server/hub_server/alembic.ini upgrade head`。
  - conftest：fixture `database_url`（Hub Server用例库）和 `agent_database_url`（Agent Runtime用例库，后续任务用）——每个用例一个独立数据库 `test_<随机串>`，用例结束后删除；`database_url` 在建库后用 Alembic 迁移到 head。另提供 helper `alembic_upgrade(url, ini_path, revision="head")`（测试里把库停在某个历史版本再升级时用；怎样把 `url` 传给 env.py 由实现者定，只要与上面的优先级一致）。管理连接串取环境变量 `TEST_DATABASE_URL`（psycopg 连接串，默认 `postgresql://agent_hub:agent_hub_dev@127.0.0.1:5432/postgres`，连到始终存在的 `postgres` 维护库）。建库/删库直接用 `psycopg` 执行 `CREATE DATABASE` / `DROP DATABASE … WITH (FORCE)`——这是 Core 没有对应 API 的测试基础设施操作，是“不写原生 SQL”的唯一例外。现有 `app` fixture 改为把 `HUB_SERVER_DATABASE_URL` 指向 `database_url`。
  - `scripts/requirements.sh`：对每个已存在的后端 workspace 成员执行 `uv export --frozen --no-dev --no-emit-workspace --format requirements.txt --package <包名> --output-file <子项目目录>/requirements.txt --quiet`（当前是 hub-server、tool-bridge；包名与目录的对应关系写在脚本里，agent 子项目出现后自动包含）。产物带精确版本与哈希；Docker 构建用 `pip install --require-hashes -r requirements.txt` 安装，镜像里不需要 uv。依赖一变就重新导出并一起提交。
  - compose 的 `db` 服务：`postgres:17`；`POSTGRES_USER=agent_hub`，`POSTGRES_PASSWORD` / `POSTGRES_DB` 取自 `deploy/.env`（`deploy/.env.example` 给开发默认值）；`deploy/postgres/init/01-create-agent-db.sql` 在数据卷首次初始化时额外建出 `agent_hub_agent_runtime` 库；端口 `127.0.0.1:5432:5432`；数据放命名卷；`pg_isready` 做 healthcheck。

- [ ] **Step 1: 起数据库并写 fixture（RED）**

```bash
uv sync
cd deploy && cp .env.example .env && docker compose up -d db && cd ..
```

在 `tests/conftest.py` 写 `database_url` / `agent_database_url` fixture 与 `alembic_upgrade` helper，并让 `app` fixture 使用 `database_url`。
Run: `pytest tests/test_auth.py -v`
Expected: FAIL（现有实现还是 SQLite：没人读 `HUB_SERVER_DATABASE_URL`，库是空的）

- [ ] **Step 2: Implement**

依赖：在 `hub-server/pyproject.toml` 加上三个依赖并 `uv lock && uv sync`，然后 `bash scripts/requirements.sh` 重新导出各子项目的 `requirements.txt`。
存储层：`extensions.py` 定义 `db`；`models.py` 定义三个模型；`app.py` 配置连接串与时区、`db.init_app(app)`、启动自检；`auth.py` / `orders.py` 改用 ORM（会话是 `db.session`；用户名重复时捕获 `sqlalchemy.exc.IntegrityError`；refresh token 的过期判断直接比较带时区的 `datetime`）；`tools.py` 的 `_to_text` 去掉 `sqlite3.Row` 分支，改为序列化 dict / list / `datetime`（`YYYY-MM-DD HH:MM:SS`，UTC）/ 字符串 / 数字，工具函数返回 `as_dict()` 的结果。对外输出格式以现有测试为准；做不到就在报告里说明取舍。
迁移：用 autogenerate 生成初始迁移并检查（应恰好是 users / refresh_tokens / orders 三次建表及其约束）。
仓库里不得再出现 SQLite：`grep -rIi sqlite hub-server tool-bridge tests` 应无结果（README 只允许在“不迁移 SQLite 历史数据”的说明里出现）。

- [ ] **Step 3: Run tests to verify they pass**

Run: `pytest`
Expected: 38 PASS，输出干净（无警告）

- [ ] **Step 4: README**

安装依赖改为 `uv sync`（不再有 `pip install -r requirements-dev.txt`），并说明各子项目的 `requirements.txt` 由 `scripts/requirements.sh` 从 `uv.lock` 导出、只给 Docker 构建用、不要手改；环境变量表 `DATABASE` → `HUB_SERVER_DATABASE_URL`；快速开始改为：`uv sync` → `cd deploy && cp .env.example .env && docker compose up -d db` → `alembic -c hub-server/hub_server/alembic.ini upgrade head` → 启动服务；目录结构与命令路径按单仓库布局更新（`python -m tool_bridge.call` 可直接执行，因为 `uv sync` 已把各子项目装进环境）；已知限制注明“不迁移 SQLite 历史数据”。

- [ ] **Step 5: Commit**

```bash
git add hub-server tool-bridge/requirements.txt scripts uv.lock tests/conftest.py deploy .gitignore README.md
git commit -m "refactor: Hub Server数据层迁移到 PostgreSQL（Flask-SQLAlchemy + Alembic），新增 docker compose 的 db 服务"
```

---

### Task 1: Hub Server简历 MCP 工具

**Files:**
- Create: `hub-server/hub_server/resumes.py`
- Modify: `hub-server/hub_server/models.py`（加 `Resume` 模型，表 `resumes`）
- Create: `hub-server/hub_server/alembic/versions/<rev>_add_resumes.py`（autogenerate 生成后检查的迁移：建 resumes 表）
- Modify: `hub-server/hub_server/app.py`（加 `from . import resumes`）
- Test: `tests/test_resumes.py`

**Interfaces:**
- Consumes: `hub_server.tools.tool`、`ToolError`；`hub_server.auth.current_user`；`hub_server.db.get_db`。
- Produces: MCP 工具 `save_resume(title: str, content: str) -> dict`、`list_resumes(limit: int = 20) -> list`、`get_resume(resume_id: int) -> dict`、`delete_resume(resume_id: int) -> dict`，注册进 `TOOLS`。字段名：`id/user_id/title/content/created_at/updated_at`（供 Task 4 转发层与前端引用）。

- [ ] **Step 1: Write the failing tests**

`tests/test_resumes.py`，复用 conftest 的 `app/client/register/login/bearer` fixture：

```python
def test_save_resume_creates_and_updates_idempotently(client, bearer):
    client.post("/api/auth/register", json={"username": "alice", "password": "password123"})
    r1 = client.post("/mcp", ...)  # 或直接调 tools.call_tool("save_resume", {...})
    # 直接调 call_tool 更简单：from hub_server.tools import call_tool
```

测试要点（用 `hub_server.tools.call_tool` 直接调，参考 `tests/test_tools.py` 风格；需要 Flask app/request context 时用 `app.test_request_context` + 手动注入用户——更简单的路径是照抄 `tests/test_integration.py` 里走 `/mcp` 端点的现成做法，二选一，实现者定）：

```python
def test_save_resume_idempotent_by_title(...):
    # save_resume(title="我的简历", content="# v1") 两次
    # 第二次不新建，content 更新为 "# v2"，两次返回的 id 相同
def test_list_resumes_only_own_and_no_content(...):
    # alice 存 2 份，bob 存 1 份；alice list 拿到 2 条，不含 content 字段
def test_get_and_delete_resume_scoped(...):
    # bob 调 get_resume(alice 的 id) → ToolError；delete 同理；本人 delete 后 get 报不存在
def test_resumes_table_created(...):
    # 用 conftest 的 alembic_upgrade(url, ini, <初始版本>) 把库停在只有 users/refresh_tokens/orders 的版本，
    # 再升到 head，resumes 表出现
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_resumes.py -v`
Expected: FAIL（`TOOLS` 中无 save_resume / ImportError）

- [ ] **Step 3: Implement**

在 `models.py` 加 `Resume` 模型（`class Resume(db.Model)`，表 `resumes`，列与约束如下；下面的 SQL 只是等价 DDL，便于对照），再用 `alembic -c hub-server/hub_server/alembic.ini revision --autogenerate -m "add resumes"` 生成迁移并检查（应只有一次建表加唯一约束，`down_revision` 指向Hub Server的初始迁移）：

```sql
CREATE TABLE IF NOT EXISTS resumes (
    id         INTEGER PRIMARY KEY GENERATED ALWAYS AS IDENTITY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title      TEXT NOT NULL,
    content    TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(user_id, title)
);
```

`resumes.py` 照 `orders.py` 模式写四个 `@tool` 函数。`save_resume` 的“同名则更新”二选一，同样不得写原生 SQL：(a) SQLAlchemy 的 PostgreSQL upsert——`sqlalchemy.dialects.postgresql` 的 `insert(Resume).values(...).on_conflict_do_update(index_elements=[Resume.user_id, Resume.title], set_={"content": ..., "updated_at": func.now()}).returning(Resume)`，执行时要加 `execution_options(populate_existing=True)`（否则同一会话里第二次 upsert 拿到的对象还是旧属性）；(b) 用 ORM“先查、有则改无则加”。归属校验照 `query_order`：`row is None or (row["user_id"] != user["id"] and user["role"] != "admin")` → `ToolError`。`app.py` 在 `from . import orders` 旁加 `from . import resumes`。

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_resumes.py tests/test_tools.py -v`
Expected: 全 PASS（test_tools 不回归）

- [ ] **Step 5: Commit**

```bash
git add hub-server/hub_server/models.py hub-server/hub_server/alembic/versions hub-server/hub_server/resumes.py hub-server/hub_server/app.py tests/test_resumes.py
git commit -m "feat: Hub Server新增简历 MCP 工具 save/list/get/delete_resume"
```

---

### Task 2: agent 服务骨架 + DeepSeek 封装

**Files:**
- Create: `agent-runtime/agent_runtime/__init__.py`、`agent-runtime/agent_runtime/deepseek.py`、`agent-runtime/agent_runtime/app.py`、`agent-runtime/agent_runtime/wsgi.py`
- Create: `agent-runtime/pyproject.toml`（uv workspace 成员，包名 `mcp-agent`，`[tool.hatch.build.targets.wheel] packages = ["agent"]`）、`agent-runtime/requirements.txt`（导出产物）
- Modify: `pyproject.toml`（`[tool.uv.sources]` 加 `mcp-agent = { workspace = true }`，`[tool.uv.workspace] members` 与根 `dependencies` 加上它）、`uv.lock`
- Test: `tests/test_agent_app.py`、`tests/test_agent_deepseek.py`

**Interfaces:**
- Consumes: 无（首个 agent 文件）。
- Produces:
  - `agent.deepseek.chat(messages: list[dict], tools: list[dict] | None = None, temperature: float = 0.3) -> tuple[str, list[dict]]`，返回 `(content, tool_calls)`，tool_calls 元素为 `{"name": str, "arguments": dict, "id": str}`。抛 `DeepseekError`（含 `.kind`："auth"/"network"/"api"）。
  - `agent.app.create_app(mcp_url=None, auth_url=None, deepseek=None) -> Flask`。deepseek 参数是可注入的 fake（ duck-typed `chat` 函数），生产默认用 `agent.deepseek` 模块级单例。
  - `agent.app` 提供 `GET /health` → `{"status": "ok"}`；`before_request` 鉴权钩子。

**Interfaces 注入约定（后续任务都靠它做测试）**：`create_app` 的 `deepseek` 参数签名为 `Callable[[list, list|None, float], tuple[str, list]] | None`，None 时用真 DeepSeek。

- [ ] **Step 1: Write the failing tests**

`tests/test_agent_deepseek.py`：

```python
def test_chat_without_api_key_raises(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    # 初始化 DeepseekClient() 抛 RuntimeError，信息含 DEEPSEEK_API_KEY

def test_chat_parses_tool_calls(monkeypatch):
    # monkeypatch openai.OpenAI 返回预制 response（content=""，
    # tool_calls=[{id, function: {name, arguments: '{"title": "x"}'}}]）
    # 断言 chat(...) 返回 ("", [{"name": ..., "arguments": {"title": "x"}, "id": ...}])
    # 即 arguments 从 JSON 字符串解析成 dict
```

`tests/test_agent_app.py`：

```python
@pytest.fixture
def agent_app(tmp_path, monkeypatch, live_server):
    # 复用 conftest.live_server（Hub Server真跑起来）做鉴权后端：
    # monkeypatch.setenv("HUB_SERVER_URL", live_server)
    # monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)  # conftest 提供的按用例隔离的库
    # monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    # return create_app()

def test_health_no_auth(agent_app):
    # GET /health → 200

def test_missing_token_401(agent_app):
    # GET /api/resume/list 无 Authorization → 401 {"error": "unauthorized"}

def test_invalid_token_401(agent_app, agent_client):
    # Authorization: Bearer garbage → 401（Hub Server /me 返回 401 被转发）

def test_valid_token_passes(agent_app):
    # 注册+登录拿 token；调一个需要鉴权的端点（此任务还没有业务端点，
    # 直接测鉴权辅助函数 verify_user(token) -> {"id", "username", "role"} 或先建一个
    # /api/me 转发端点）
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_agent_deepseek.py tests/test_agent_app.py -v`
Expected: FAIL（ModuleNotFoundError: agent）

- [ ] **Step 3: Implement**

`agent-runtime/agent_runtime/deepseek.py`：模块级 `class DeepseekError(Exception)`（带 kind）；`DeepseekClient` 包装 `openai.OpenAI(api_key=..., base_url="https://api.deepseek.com")`，构造时无 `DEEPSEEK_API_KEY` 即 `raise RuntimeError`；`chat()` 调 `client.chat.completions.create(model="deepseek-chat", ...)`，把 `openai` 异常归类为 DeepseekError（连接错误→network，401→auth，其余→api），tool_calls 的 `function.arguments`（JSON 字符串）`json.loads` 成 dict。

`agent-runtime/agent_runtime/app.py`：`create_app(mcp_url=None, auth_url=None, deepseek=None)` 工厂。鉴权：`before_request`（放行 `health`），用 `requests.get(f"{auth_url}/api/auth/me", headers=...)` 验 token，非 200 → 401；成功则把 `g.user` 设为响应 JSON。`auth_url`/`mcp_url` 默认取环境变量（见 Global Constraints）。`deepseek` 存到 `app.config["DEEPSEEK"]`（callable）。`agent-runtime/agent_runtime/wsgi.py` 照 `tool_bridge/wsgi.py` 抄。`agent-runtime/pyproject.toml`：依赖 flask、requests、openai、gunicorn（与现有两个子项目相同的固定版本写法；装好后 `uv lock && uv sync && bash scripts/requirements.sh`）。

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_agent_app.py tests/test_agent_deepseek.py -v`
Expected: 全 PASS

- [ ] **Step 5: Commit**

```bash
git add agent-runtime/ pyproject.toml uv.lock tests/test_agent_app.py tests/test_agent_deepseek.py
git commit -m "feat: agent 服务骨架：JWT 透传鉴权 + DeepSeek 客户端封装"
```

---

### Task 3: 会话与消息存储（history.py，PostgreSQL + Flask-SQLAlchemy + Alembic）

**Files:**
- Create: `agent-runtime/agent_runtime/extensions.py`（`db = SQLAlchemy(...)` 实例）、`agent-runtime/agent_runtime/models.py`（`ChatSession` / `Message`——模型名用 `ChatSession`，避免和 SQLAlchemy 的 `Session` 混淆）、`agent-runtime/agent_runtime/history.py`
- Create: `agent-runtime/agent_runtime/alembic.ini`、`agent-runtime/agent_runtime/alembic/env.py`、`alembic/script.py.mako`、`alembic/versions/<rev>_init_schema.py`（autogenerate 生成后检查的初始迁移：sessions / messages）
- Modify: `agent-runtime/agent_runtime/app.py`（数据库配置、`db.init_app(app)`、启动自检）、`agent-runtime/pyproject.toml`（依赖加 `Flask-SQLAlchemy==3.1.1`、`psycopg[binary]==3.3.9`、`alembic==1.20.1`）、`agent-runtime/requirements.txt`（重新导出）、`uv.lock`、`tests/conftest.py`
- Test: `tests/test_agent_history.py`

**Interfaces:**
- Consumes: PostgreSQL（Agent Runtime自己的库，连接串 `AGENT_RUNTIME_DATABASE_URL`）；Task 0 的 conftest helper `alembic_upgrade(url, ini_path, revision)`。
- Produces:
  - `extensions.py`：`db = SQLAlchemy(session_options={"expire_on_commit": False})`（写法与 `hub_server/extensions.py` 一致，两个子项目各自一个实例）。
  - `models.py`：`class ChatSession(db.Model)`（表 `sessions`）、`class Message(db.Model)`（表 `messages`），列与约束：
    `sessions(session_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, kind TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now())`、
    `messages(id INTEGER PRIMARY KEY GENERATED ALWAYS AS IDENTITY, session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE, role TEXT NOT NULL, content TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now())`。每个模型提供 `as_dict() -> dict`。
  - `create_app`：`app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get("AGENT_RUNTIME_DATABASE_URL") or <默认连接串>`（默认值见 Global Constraints），会话时区固定为 UTC（写法同 Task 0），调用 `db.init_app(app)`，并做启动自检（`alembic_version` 表不存在则抛 `RuntimeError`，中文提示执行下面的升级命令；测试传入的库已迁移，所以自检在测试里自然通过）。
  - history 函数都带可选参数 `session: Session | None = None`，为 None 时用当前应用上下文里的 `db.session`（请求内使用）；单元测试直接传入绑定到测试引擎的 `Session`：
    - `create_session(user_id: int, kind: str, session: Session | None = None) -> str`（返回 uuid4 session_id；kind 为 "chat" 或 "resume"）
    - `get_session_row(session_id: str, session: Session | None = None) -> dict | None`（键：`session_id, user_id, kind, created_at`）
    - `append_message(session_id: str, role: str, content: str, session: Session | None = None) -> None`（role: "user"/"assistant"/"tool"）
    - `list_messages(session_id: str, limit: int = 200, session: Session | None = None) -> list[dict]`（按 id 升序，键：`id, session_id, role, content, created_at`）
  - 应用代码不写原生 SQL（同 Global Constraints）。时间列返回给接口/LLM 时用 ISO 字符串（UTC）。
  - Alembic：`agent-runtime/agent_runtime/alembic.ini`（`script_location = %(here)s/alembic`），`env.py` 里 `from agent_runtime.extensions import db` 并导入全部模型模块，`target_metadata = db.metadata`，连接串优先级：命令行 `-x url=` → 环境变量 `AGENT_RUNTIME_DATABASE_URL` → 默认值。升级命令（仓库根目录执行）：`alembic -c agent-runtime/agent_runtime/alembic.ini upgrade head`。
  - conftest：`agent_database_url` 改为建库后用 Alembic 迁移到 head；另提供 fixture `agent_db`，返回绑定到该库（独立引擎）的 `Session`，供单元测试使用。

- [ ] **Step 1: Write the failing tests**

```python
def test_create_and_get_session(agent_db):
    sid = create_session(1, "chat", session=agent_db)
    row = get_session_row(sid, session=agent_db)
    assert row["user_id"] == 1 and row["kind"] == "chat"

def test_append_and_list_messages_ordered(agent_db):
    # append 三条（user/assistant/user），list_messages 按 id 升序、content 逐一对应

def test_list_messages_limit_keeps_latest(agent_db):
    # append 5 条，limit=2 → 返回最后 2 条且顺序仍升序
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_agent_history.py -v`
Expected: FAIL（ModuleNotFoundError / ImportError）

- [ ] **Step 3: Implement**

`uv lock && uv sync && bash scripts/requirements.sh` 后实现上面的接口。history 函数全部走表达式 API（`select()`、`db.session.add()` / `session.scalars()` 等）。迁移用 autogenerate 生成并检查（应恰好是 sessions / messages 两次建表及外键）。

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_agent_history.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add agent uv.lock tests/test_agent_history.py tests/conftest.py
git commit -m "feat: agent 会话与消息 PostgreSQL 存储（Flask-SQLAlchemy + Alembic）"
```

---

### Task 4: Tool Bridge REST 工具代理（mcp_tools.py）+ 简历转发端点

**Files:**
- Create: `agent-runtime/agent_runtime/mcp_tools.py`
- Modify: `agent-runtime/agent_runtime/app.py`（加 /api/resume/list、/api/resume/<id>、DELETE 端点）
- Test: `tests/test_agent_mcp_tools.py`

**Interfaces:**
- Consumes: Tool Bridge `POST /api/tools/<name>/call`（请求头 Bearer token，响应 `{"tool", "success", "data"|"error"}`）；conftest 的 `live_server`（Hub Server）。
- Produces:
  - `agent.mcp_tools.call_mcp_tool(name: str, arguments: dict, token: str, mcp_url: str) -> str`：成功返回工具结果文本/JSON 字符串；失败（success:false）返回错误描述字符串；连接失败抛 `ToolProxyError`（app 层转 502）。
  - `agent.mcp_tools.resume_tool_definitions() -> list[dict]`：给 DeepSeek 的 tools 参数（OpenAI function calling 格式）：`save_resume(title, content)` 和 `list_resumes()`，description 中文。
  - REST 端点（Task 2 的 app 上追加）：`GET /api/resume/list`、`GET /api/resume/<int:resume_id>`、`DELETE /api/resume/<int:resume_id>`，均转发到Tool Bridge对应工具，返回 `{"success": ..., "data"|"error"}`。

- [ ] **Step 1: Write the failing tests**

fixture：`live_server`（Hub Server）+ 据此起一个Tool Bridge（照 `tests/test_integration.py` 里现成的Tool Bridge启动方式抄，若无则用 `tool_bridge.app.create_app(mcp_url=live_server+"/mcp")` + make_server 起随机端口）：

```python
def test_call_mcp_tool_roundtrip(second_server, token):
    # 经代理调 save_resume 再 list_resumes，data 里有刚存的 title

def test_call_mcp_tool_business_failure(second_server, token):
    # get_resume(99999) → 返回含"不存在"的错误字符串（success false 不抛异常）

def test_tool_definitions_shape():
    # resume_tool_definitions() 返回 2 个定义，name/parameters/description 齐全，
    # save_resume 的 required == ["title", "content"]

def test_resume_rest_endpoints(agent_app_with_p2, token):
    # GET /api/resume/list → 200 {"success": true, "data": [...]}
    # DELETE /api/resume/<不存在 id> → 200 {"success": false, "error": ...}
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_agent_mcp_tools.py -v`
Expected: FAIL

- [ ] **Step 3: Implement**

`mcp_tools.py`：`requests.post(f"{mcp_url}/api/tools/{name}/call", json=arguments, headers={"Authorization": f"Bearer {token}"}, timeout=30)`；`requests.RequestException` → `ToolProxyError`。三个 REST 端点在 app.py 里调 `call_mcp_tool("list_resumes", {...}, ...)` 等，包成 `{"success", "data"/"error"}`。

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_agent_mcp_tools.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add agent-runtime/agent_runtime/mcp_tools.py agent-runtime/agent_runtime/app.py tests/test_agent_mcp_tools.py
git commit -m "feat: agent 经Tool Bridge REST 代理 MCP 工具 + 简历转发端点"
```

---

### Task 5: chat agent 端点

**Files:**
- Create: `agent-runtime/agent_runtime/chat_agent.py`
- Modify: `agent-runtime/agent_runtime/app.py`（POST /api/chat、GET /api/chat/<session_id>/messages）
- Test: `tests/test_agent_chat.py`

**Interfaces:**
- Consumes: Task 2 的 `app.config["DEEPSEEK"]` callable、`g.user`；Task 3 的 history 函数。
- Produces:
  - `agent.chat_agent.SYSTEM_PROMPT: str`（中文日常聊天助手人设）。
  - `agent.chat_agent.build_messages(history_rows: list[dict], new_message: str) -> list[dict]`：system + 最近 40 条历史 + 新消息。
  - `POST /api/chat`：body `{"session_id?": str, "message": str}` → `{"session_id": str, "reply": str}`。session_id 缺失则 `create_session(user["id"], "chat")`；不属于当前用户的 session → 404。
  - `GET /api/chat/<session_id>/messages` → `[{"role", "content", "created_at"}, ...]`（仅本人）。

- [ ] **Step 1: Write the failing tests**

复用 Task 2 的 `agent_app` fixture + `fake_deepseek`（直接传 `deepseek=lambda messages, tools=None, temperature=0.3: ("收到：" + messages[-1]["content"], [])`）：

```python
def test_chat_first_message_creates_session(agent_client, token):
    # POST /api/chat {"message": "你好"} → 200，session_id 非空，reply == "收到：你好"

def test_chat_context_carries_history(agent_client, token):
    # 连发两条，fake_deepseek 记录收到的 messages；第二条调用时
    # messages 里包含第一条的 user+assistant（上下文连贯）

def test_chat_wrong_users_session_404(agent_client, token_a, token_b):
    # a 开会话，b 用 a 的 session_id 发消息 → 404

def test_chat_history_endpoint(agent_client, token):
    # 发两条后 GET /api/chat/<sid>/messages → 4 条（2 user + 2 assistant），按时间升序
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_agent_chat.py -v`
Expected: FAIL

- [ ] **Step 3: Implement**

`chat_agent.py` 常量 `MAX_HISTORY = 40`。端点流程：验 session（无则建）→ `append_message(user)` → `build_messages` → `app.config["DEEPSEEK"](messages)` → `append_message(assistant)` → 返回。DeepseekError 由 app 层 errorhandler 转 502 `{"error": "llm_unavailable"}`。

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_agent_chat.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add agent-runtime/agent_runtime/chat_agent.py agent-runtime/agent_runtime/app.py tests/test_agent_chat.py
git commit -m "feat: 日常聊天 agent 端点（多轮上下文 + 会话隔离）"
```

---

### Task 6: resume agent 端点（工具循环）

**Files:**
- Create: `agent-runtime/agent_runtime/resume_agent.py`
- Modify: `agent-runtime/agent_runtime/app.py`（POST /api/resume/chat、GET /api/resume/chat/<session_id>/messages）
- Test: `tests/test_agent_resume.py`

**Interfaces:**
- Consumes: Task 3 history、Task 4 `resume_tool_definitions()`/`call_mcp_tool()`、Task 2 `app.config["DEEPSEEK"]`。
- Produces:
  - `agent.resume_agent.SYSTEM_PROMPT: str`（中文，说明：生成 Markdown 简历、简历正文放在 ```markdown 代码块里输出、主动询问缺失信息、改完建议保存）。
  - `agent.resume_agent.run(messages: list[dict], token: str, mcp_url: str, deepseek: Callable) -> str`：agent 循环，最多 `MAX_LOOPS = 8` 次工具往返；返回最终 assistant 文本。
  - `POST /api/resume/chat`：同 /api/chat 的请求/响应形状。
  - `GET /api/resume/chat/<session_id>/messages`：同 Task 5 形状。

- [ ] **Step 1: Write the failing tests**

```python
def test_resume_agent_calls_save_tool(agent_env, token):
    # fake_deepseek 第一次返回 tool_call save_resume(title=..., content=...)，
    # 第二次返回最终文本"已保存"
    # mock/捕获 call_mcp_tool 的转发参数；断言 save_resume 被以正确参数调用过、
    # 最终 reply == "已保存"、tool 结果被回传给第二次 LLM 调用（role="tool"）

def test_resume_agent_loop_cap(agent_env, token):
    # fake_deepseek 永远返回 tool_call；9 次后停止，reply 含"未能完成"提示

def test_resume_chat_rest(agent_client, token):
    # POST /api/resume/chat {"message": "帮我写简历"} → 200 {"session_id", "reply"}

def test_resume_chat_history_isolated(agent_client, token_a, token_b):
    # 同 Task 5 的 404 测试
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_agent_resume.py -v`
Expected: FAIL

- [ ] **Step 3: Implement**

循环：`deepseek(messages, tools=resume_tool_definitions())` → 有 tool_calls 则逐个 `call_mcp_tool(name, args, token, mcp_url)`，把 assistant（含 tool_calls）与 tool 结果按 OpenAI 消息格式追加，继续循环；无 tool_calls 则返回 content。工具执行失败不抛出，把错误文本作为 tool 消息回传让 LLM 自行处理。历史构建同 chat_agent（MAX_HISTORY=40），tool 中间消息只在当前请求的循环内存活，不写入 history（history 只存最终 user/assistant 两条）。

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_agent_resume.py tests/test_agent_chat.py -v`
Expected: 全 PASS

- [ ] **Step 5: Commit**

```bash
git add agent-runtime/agent_runtime/resume_agent.py agent-runtime/agent_runtime/app.py tests/test_agent_resume.py
git commit -m "feat: 简历生成 agent（DeepSeek 工具循环，经Tool Bridge保存简历）"
```

---

### Task 7: 集成测试 + README 更新

**Files:**
- Test: `tests/test_agent_integration.py`
- Modify: `README.md`

**Interfaces:**
- Consumes: 全部前序任务的成品。
- Produces: 端到端验证（Hub Server真跑 + Tool Bridge真跑 + agent app test_client + fake DeepSeek）；README 新增Agent Runtime/Web Console章节、环境变量表补 `DEEPSEEK_API_KEY`/`TOOL_BRIDGE_URL`/`HUB_SERVER_URL`/`AGENT_RUNTIME_DATABASE_URL`、启动命令（含 `cd deploy && docker compose up -d db` 与两条 Alembic 升级命令）；依赖已由 uv workspace 管理（Task 2 已把 agent 加为成员）。

- [ ] **Step 1: Write the failing test**

```python
def test_full_flow_register_chat_save_resume(live_server, tmp_path):
    # 起Tool Bridge（照 test_integration.py），create_app(deepseek=fake, ...)
    # 注册→登录→POST /api/chat 两轮（上下文连贯）
    # → POST /api/resume/chat（fake 触发 save_resume）
    # → GET /api/resume/list 出现新简历 → GET /api/resume/<id> 全文一致
    # → DELETE 后 list 为空
```

- [ ] **Step 2: Run to verify it fails, then pass**

Run: `python -m pytest tests/test_agent_integration.py -v` → FAIL → 实现（主要是 fixture 组装，无新业务代码）→ PASS。

- [ ] **Step 3: 全量回归**

Run: `python -m pytest`
Expected: 全部 PASS（原 38 个用例 + 新增）。

- [ ] **Step 4: Update README**

README：架构图加Agent Runtime/Web Console、快速开始加 8003 启动命令与 `DEEPSEEK_API_KEY` 说明、接口清单加Agent Runtime表格、环境变量表补 4 个新变量、目录结构改为单仓库布局（hub-server / tool-bridge / agent / frontend / deploy / tests），命令路径按新布局更新、已知限制注明"简历内容会发送到 DeepSeek 第三方 API"。

- [ ] **Step 5: Commit**

```bash
git add tests/test_agent_integration.py README.md
git commit -m "feat: agent 端到端集成测试与文档"
```

---

### Task 8: Vue 前端骨架（工程 + 登录）

**Files:**
- Create: `web-console/` 整个 Vite 工程（package.json、vite.config.js、index.html、README.md、src/main.js、src/App.vue、src/router.js、src/api.js、src/stores/auth.js、src/views/LoginView.vue）——目录已存在（目前只有 `.gitignore` 与 README 占位）
- Modify: 无（后端子项目在本任务不动）

**Interfaces:**
- Consumes: Hub Server `/api/auth/register|login|refresh`；`HUB_SERVER_URL`。
- Produces:
  - `web-console/src/api.js`：`request(path, {method, body, auth}) -> Promise<any>`，自动带 Bearer、401 时尝试 refresh 一次后重放、再失败清 token 并 `router.push("/login")`。
  - `web-console/src/stores/auth.js`（Pinia）：`state: {accessToken, refreshToken, user}`，`actions: login(username, password), register(username, password), logout()`，持久化 localStorage（key：`agent_hub_auth`）。
  - `web-console/README.md`：安装、启动（`npm install` / `npm run dev`）、dev 代理指向 8001/8003 的说明、前端手动验收清单的落点。
  - `web-console/vite.config.js` 代理：`/api/auth` → `http://127.0.0.1:8001`，其余 `/api` → `http://127.0.0.1:8003`。

无自动化测试（演示项目，前端靠 Task 10 人工验收 + 手动冒烟）；验证方式为 `npm run dev` 后浏览器走通注册→登录→跳 /chat。后端联调方式写进 `web-console/README.md`（三个后端服务在同仓库的 `hub-server/`、`tool-bridge/`、`agent-runtime/`）。

- [ ] **Step 1: Scaffold**

```bash
cd frontend && npm create vite@latest . -- --template vue
npm install vue-router@4 pinia marked dompurify
```

（node 22 与 npm 已安装。`npm create vite` 在非交互终端会卡在交互提问：直接手写等价的最小工程文件，依赖用 `npm install` 安装当前稳定版并提交 package-lock.json。）

- [ ] **Step 2: Implement router/stores/api/LoginView**

路由：`/login`、`/chat`、`/resume`，全局前置守卫无 token 去 /login。LoginView：用户名+密码两个输入框、登录/注册两个按钮、错误提示条。

- [ ] **Step 3: Manual smoke test**

`npm run dev`，浏览器注册新用户→登录→跳转到 /chat（空页面即可）→刷新仍在（token 持久化）→点登出回 /login。

- [ ] **Step 4: Commit**

```bash
cd frontend
git add -A .
git commit -m "feat: Vue 前端骨架：登录注册 + 路由守卫 + token 管理"
```

---

### Task 9: 聊天页与简历页

**Files:**
- Create: `web-console/src/components/MessageBubble.vue`、`web-console/src/components/ResumePreview.vue`、`web-console/src/views/ChatView.vue`、`web-console/src/views/ResumeView.vue`
- Modify: `web-console/src/App.vue`（顶栏：用户名、登出、导航到 /chat /resume）

（全部在 `web-console/` 内；后端子项目不动。）

**Interfaces:**
- Consumes: Task 8 的 `request()`；Agent Runtime `POST /api/chat`、`GET /api/chat/<sid>/messages`、`POST /api/resume/chat`、`GET /api/resume/chat/<sid>/messages`、`GET /api/resume/list`、`GET /api/resume/<id>`、`DELETE /api/resume/<id>`。
- Produces: 完整可用的两个页面。

- [ ] **Step 1: ChatView**

气泡列表 + 输入框 + 发送按钮（Enter 发送）；session_id 存 localStorage（key：`mcp_chat_session`），挂载时若有 sid 则拉 `GET messages` 恢复历史；"新建会话"按钮清 localStorage 并清空界面。`MessageBubble.vue`：props `{role, content}`，user 右侧蓝底、assistant 左侧白底。

- [ ] **Step 2: ResumeView**

三栏 grid（左 240px 简历列表 / 中 auto 对话 / 右 40% 预览）：
- 左栏：`GET /api/resume/list`；点某份 → `GET /api/resume/<id>` 取全文 → 新建会话并以"这是我的简历《title》，以下是内容，请基于它继续优化：\n\n<content>"作为首条消息发送；每项带删除按钮（confirm 后 DELETE，刷新列表）。
- 中栏：同 ChatView 的对话逻辑（session key：`mcp_resume_session`）。
- 右栏 `ResumePreview.vue`：props `{markdown}`；从最新 assistant 消息中提取 ```markdown 代码块（无代码块则找以 `# ` 开头的行起头的正文段落），`marked.parse` 后 `DOMPurify.sanitize` 再 v-html；顶部"复制 Markdown"按钮（`navigator.clipboard.writeText`）。

- [ ] **Step 3: Manual smoke test（后端全链路）**

三个终端起 8001/8002/8003（8003 需真实 `DEEPSEEK_API_KEY`）+ `npm run dev`：聊天多轮上下文连贯；简历页粘贴一段素材 → 生成 Markdown 预览 → 对话让它保存 → 左栏出现 → 刷新页面历史恢复 → 点开历史简历继续优化 → 删除。

- [ ] **Step 4: Commit**

```bash
cd frontend
git add src/
git commit -m "feat: 聊天页与简历页（对话 + 三栏简历工作台 + Markdown 预览）"
```

---

### Task 10: 安全加固与收尾

**Files:**
- Modify: `agent-runtime/agent_runtime/app.py`（flask-cors 限 5173）、`README.md`（补充说明）、`web-console/README.md`（前端手动验收清单）
- Test: `tests/test_agent_security.py`

- [ ] **Step 1: Write the failing tests**

```python
def test_cors_only_dev_origin(agent_client):
    # OPTIONS /api/chat 带 Origin: http://localhost:5173 → 放行
    # Origin: http://evil.com → 无 CORS 头

def test_resume_preview_xss_covered():
    # 单测 ResumePreview 的提取逻辑不现实（.vue），改为在 README 手测清单中列明；
    # 本测试文件只测后端：markdown 内容经 /api/resume/<id> 原样存取、
    # 保存时 content 中 <script> 不被后端篡改（前端负责 sanitize）
```

- [ ] **Step 2: Implement + verify**

flask-cors：`CORS(app, origins=["http://localhost:5173", "http://127.0.0.1:5173"])`，依赖加进 `agent-runtime/pyproject.toml`（`uv lock && uv sync && bash scripts/requirements.sh`）。Run: `pytest tests/test_agent_security.py -v` → PASS。

- [ ] **Step 3: 全量回归 + README 手测清单**

Run: `python -m pytest` → 全 PASS。`web-console/README.md` 加"手动验收清单"小节（Review Focus 的 5 条，逐条写成可勾选的操作步骤）。

- [ ] **Step 4: Commit**

```bash
git add agent-runtime/agent_runtime/app.py agent-runtime/pyproject.toml uv.lock tests/test_agent_security.py README.md web-console/README.md
git commit -m "feat: agent CORS 白名单与安全收尾"
```

---

### Task 11: Docker Compose 部署全套服务

**Files:**
- Create: `hub-server/Dockerfile`、`tool-bridge/Dockerfile`、`agent-runtime/Dockerfile`（三个镜像同一种写法：多阶段构建，基础镜像 `python:3.14-slim`——构建阶段先 `pip install --require-hashes -r requirements.txt` 安装该子项目由 uv.lock 导出的依赖，再拷入子项目代码；运行阶段只带安装好的依赖与代码，镜像里不装 uv；启动 gunicorn 监听容器内 `0.0.0.0:8000`；入口分别是 `hub_server.wsgi:app`、`tool_bridge.wsgi:app`、`agent.wsgi:app`。若某个依赖在 Python 3.14 上装不上，退到 `python:3.12-slim` 并在报告里说明）
- Create: `gateway/Dockerfile`（node 构建静态产物 → nginx 托管 + 反向代理）、`gateway/nginx/default.conf.template`（`/api/auth` → `$UPSTREAM_HUB_SERVER`，其余 `/api` → `$UPSTREAM_AGENT_RUNTIME`，与 `vite.config.js` 同规则；上游地址用官方 nginx 镜像的 `/etc/nginx/templates` 模板机制由环境变量注入；前端路由用 `try_files … /index.html` 兜底）、`.dockerignore（仓库根）`
- Create: `hub-server/.dockerignore`、`tool-bridge/.dockerignore`、`agent-runtime/.dockerignore`
- Modify: `deploy/docker-compose.yml`（加 `migrate-hub-server`、`migrate-agent-runtime`、`hub-server`、`tool-bridge`、`agent-runtime`、`gateway`）、`deploy/.env.example`、`README.md`、`web-console/README.md`

**Interfaces:**
- Consumes: 全部前序任务的成品；compose 的 `db` 服务。
- Produces: 在 `deploy/` 目录执行 `docker compose up -d --build` 一条命令起全套：
  - `migrate-hub-server` / `migrate-agent-runtime`：一次性服务，分别用 hub-server、agent-runtime 的镜像执行各自的 `alembic -c … upgrade head`；`depends_on: db`（healthy）。`hub-server`、`agent-runtime` 依赖对应的迁移服务成功结束（`condition: service_completed_successfully`）。
  - `hub-server`：容器内 8000，不对宿主机开放端口；环境变量 `HUB_SERVER_DATABASE_URL`、`JWT_SECRET`（来自 `deploy/.env`，未设置则拒绝启动，给中文提示）。
  - `tool-bridge`：容器内 8000，不对宿主机开放端口；`HUB_SERVER_MCP_URL=http://hub-server:8000/mcp`；`depends_on: hub-server`（healthy）。
  - `agent-runtime`：容器内 8000，不对宿主机开放端口；`TOOL_BRIDGE_URL=http://tool-bridge:8000`、`HUB_SERVER_URL=http://hub-server:8000`、`AGENT_RUNTIME_DATABASE_URL`、`DEEPSEEK_API_KEY`（来自 `deploy/.env`）；`depends_on: db`（healthy）、`tool-bridge`（healthy）。
  - `gateway`：由 `web-console/` 构建的 nginx 镜像，环境变量 `UPSTREAM_HUB_SERVER=http://hub-server:8000`、`UPSTREAM_AGENT_RUNTIME=http://agent-runtime:8000`；宿主机 8080 → 容器 80，是整套应用的唯一入口；`depends_on: hub-server`、`agent-runtime`（healthy）。
  - 三个后端服务各带 `/health` healthcheck；各 `.dockerignore` 排除 `__pycache__`、`.venv`、`node_modules`、`dist`、测试与文档。
  - README 新增“Docker Compose 部署”一节（`cd deploy && cp .env.example .env` → 填 `DEEPSEEK_API_KEY` / `JWT_SECRET` → `docker compose up -d --build` → 访问 `http://localhost:8080`）；`web-console/README.md` 补镜像构建与 `UPSTREAM_*` 说明。

- [ ] **Step 1: 写 Dockerfile / nginx.conf / compose 服务**

前端 `nginx.conf` 的代理规则必须与 `vite.config.js` 一致；前端代码里不得出现写死的主机名或端口（Global Constraints）。

- [ ] **Step 2: 构建并启动**

```bash
cd deploy && docker compose config -q && docker compose up -d --build
```

Expected: 六个服务就绪——`db`、`hub-server`、`tool-bridge`、`agent-runtime`、`gateway` 为 `Up (healthy)`，`migrate-hub-server`、`migrate-agent-runtime` 为 `Exited (0)`（`docker compose ps -a`）。

- [ ] **Step 3: 接口冒烟（controller 另用真实 DeepSeek Key 做浏览器端到端验收）**

```bash
for p in server client agent; do docker compose exec $p python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8000/health').read().decode())"; done
curl -s -o /dev/null -w '%{http_code}\n' localhost:8080/api/auth/me      # 401（经 nginx 到达Hub Server，反向代理通了）
curl -s -o /dev/null -w '%{http_code}\n' localhost:8080/api/resume/list    # 401（经 nginx 到达Agent Runtime）
curl -s -o /dev/null -w '%{http_code}\n' localhost:8080/        # 200（前端页面）
```

- [ ] **Step 4: Commit**

```bash
git add hub-server/Dockerfile hub-server/.dockerignore tool-bridge/Dockerfile tool-bridge/.dockerignore agent-runtime/Dockerfile agent-runtime/.dockerignore gateway/Dockerfile gateway/nginx/default.conf.template .dockerignore（仓库根） deploy/docker-compose.yml deploy/.env.example README.md web-console/README.md
git commit -m "feat: Docker Compose 部署全套服务（db + 迁移 + server + client + agent + nginx）"
```
