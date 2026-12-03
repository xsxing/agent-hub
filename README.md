# Agent Hub（agent-hub）：Hub Server + Tool Bridge + Agent Runtime + Web Console

单仓库内的三个后端服务、gateway、工作区沙箱与一个 Web Console，Tool Bridge 通过 MCP 协议调用 Hub Server；数据统一存 PostgreSQL。
Agent Runtime 基于 LangGraph：agent 由"系统提示词 + 工具集 + 模型配置"声明，
状态由 Postgres checkpointer 持久化，支持事件、审批、checkpoint/回退、用户级 memory、
上下文压缩、工作区工具（按工作区容器隔离执行）与 planner/executor 编排。

| 目录 | 角色 | 默认端口 |
|---|---|---|
| `hub-server/` | Hub Server：MCP 服务端（Streamable HTTP `/mcp`、SSE `/sse`+`/messages/`；tools/resources/prompts/进度通知）+ 用户系统 | 8001 |
| `tool-bridge/` | Tool Bridge：调用方，进程内复用 MCP 会话调用 Hub Server 的工具，对外提供 REST 接口和命令行 | 8002 |
| `agent-runtime/` | Agent Runtime：AI agent 服务（自研运行时：chat / resume / general / planner / executor / planning） | 8003 |
| `sandbox/` | 工作区沙箱：按 `(user_id, workspace_id)` 创建/复用隔离容器执行 Terminal/FileEditor/Glob/Grep；唯一挂 Docker socket 的服务 | 不开放（compose 内部 8000） |
| `web-console/` | Web Console：Vue 3 前端源码（统一对话 `/agents/chat`、简历工作台、技能、知识库、设置与用户） | 5173（Vite dev） |
| `gateway/` | Gateway：nginx 静态资源 + SPA fallback + `/api` 与 MCP（`/mcp`、`/sse`、`/messages/`）反向代理（整套应用唯一入口） | 8080 |

> 目录、Python 包和 compose 服务统一使用同一套名称：Hub Server=`hub-server/` / `hub_server`，
> Tool Bridge=`tool-bridge/` / `tool_bridge`，Agent Runtime=`agent-runtime/` / `agent_runtime`，
> Sandbox=`sandbox/`，Web Console=`web-console/`，Gateway=`gateway/`。
> JWT `issuer` 与 MCP `serverInfo.name` 统一为 `hub-server`；升级后旧令牌失效，需要重新登录。

## 界面预览

### 对话

![Agent Hub 统一对话页：绑定退款政策技能与产品知识库](docs/images/app-chat.png)

> 统一对话页 `/agents/chat`：左侧为工作区与会话侧栏，顶部可切换 agent、模型与思考等级；
> 绑定「退款政策」技能和「产品知识库」后，回答按检索结果给出 `[1]`/`[2]` 引用。

### 知识库

![Agent Hub 知识库：文档入库与检索片段](docs/images/app-knowledge.png)

> 知识库页 `/knowledge`：管理知识库与文档、查看入库状态，并用「检索片段」验证 BGE-M3 向量召回；
> 右侧示例为「产品知识库」中 `refund-policy.md` 的检索结果。

```
浏览器 / MCP 客户端
   │
   ▼
gateway/nginx :8080
   ├── /api/auth/*、/api/admin/*、/api/model-config/{options,providers} ──▶ hub-server :8001
   ├── /mcp、/sse、/messages/（MCP）──────────────────────────────────────▶ hub-server :8001
   └── 其余 /api ────────────────────────────────────────────────────────▶ agent-runtime :8003
                                                                             │
                        agent-runtime ── JWT ──▶ hub-server GET /api/auth/me │
                        agent-runtime ── 工具发现/调用 ──▶ tool-bridge :8002 ──MCP──▶ hub-server /mcp
                        agent-runtime ── 工作区工具 ──▶ sandbox :8000 ──▶ 工作区容器（--network none）
                        MCP 客户端 ── Streamable HTTP /mcp 或 SSE /sse+/messages/ ──▶ gateway :8080
```

## 总体架构

### 设计图

```
┌────────────────────────────── 浏览器 ──────────────────────────────┐
│  Vue 3 前端：对话（/agents/chat）/ 简历工作台 / 技能 / 知识库      │
└────────────────────────────────┬───────────────────────────────────┘
                                 │ 同源 HTTP
                    ┌────────────▼────────────┐
                    │ gateway: nginx :8080    │
                    │ 静态资源 + /api、MCP 代理 │
                    └───┬─────────────────┬───┘
      /api/auth /admin  │                 │ 其余 /api
      /model-config     │                 │
                        ▼                 ▼
              ┌─────────────────┐  ┌─────────────────────────────────────┐
              │ hub-server      │  │ agent-runtime                       │
              │ 用户 / JWT      │  │ app.py：鉴权、校验、会话、响应      │
              │ 订单 / 简历     │  │ agents.py：Agent 注册表             │
              │ MCP /mcp /sse   │  │ framework：循环 / 工具 / 网关 /     │
              └───────┬─────────┘  │            事件 / 工作区 / 编排      │
                      ▲            └───────┬──────────────┬──────────────┘
                      │ MCP                │              │
              ┌───────┴─────────┐          │              │ 运行/事件/文件
              │ tool-bridge     │◀─────────┘              ▼
              │ REST 工具代理   │  工具发现/执行   ┌──────────────────────┐
              └─────────────────┘                  │ PostgreSQL           │
                                                   │  hub_server          │
                                                   │  agent_runtime       │
                                                   └──────────────────────┘
                                                   ┌──────────────────────┐
                                                   │ workspace 命名卷      │
                                                   │ 默认关闭，按需启用    │
                                                   └──────────────────────┘
```

> **工作区沙箱**：启用工作区工具时，`agent-runtime` 不再在自身进程内执行 Terminal/FileEditor/
> Glob/Grep，而是带内部令牌调用 `sandbox` 服务（`http://sandbox:8000`）。`sandbox` 是唯一挂载
> `/var/run/docker.sock` 的服务：它为每个 `(user_id, workspace_id)` 创建/复用一个隔离容器
> （`--network none`、只读根、非 root、cap-drop、pids/内存/CPU 限制），只把当前工作区目录
> `<user_id>/workspaces/<workspace_id>` 挂进容器。同一工作区的会话共享容器与 `/workspace`，
> 不同工作区互不可见。`sandbox` 不发布宿主机端口，也不被 gateway 反向代理；`agent-runtime`
> 不持有 Docker socket。Docker socket 是高权限接口，只应在受信任的宿主机部署。

### 模块设计

```
agent-runtime/agent_runtime/
├── app.py               FastAPI：鉴权、统一 run 响应、审批/checkpoint/memory/context 路由
├── agents.py            Agent 注册表：name -> AgentSpec
├── graph_persistence.py LangGraph Postgres checkpointer/store 生命周期
├── setup_langgraph.py   部署迁移：初始化 LangGraph checkpointer/store 表
├── approvals/           ApprovalStore / 审批 API / 超时 sweeper
├── checkpoints/         CheckpointStore / 回退 / 简历快照
├── context/             token 预算 / 工具结果清理 / 结构化摘要 / context API
├── memory/              LangGraph Store memory / 提炼 / 管理 API
├── framework/
│   ├── models.py        pydantic：Event / ToolSpec / AgentSpec / AgentResult
│   ├── agent.py         LangGraph StateGraph：prepare_context -> model -> execute_tools
│   ├── llm_adapter.py   BaseChatModel 适配现有 LLMGateway
│   ├── tools.py         ToolSource / ResolvedTools（Tool Bridge REST / 工作区）
│   ├── persistence.py   RunStore / EventStore / FileStore
│   ├── workspace.py     工作区（<user_id>/workspaces/<workspace_id>）+ sandbox 客户端
│   ├── orchestration.py planning/executor、delegate、handoff 编排子图
│   └── presets/         chat / resume / general / planning
├── knowledge/ skills/   知识库与技能
└── models.py            ORM：sessions / messages / agent_runs / agent_events /
                         agent_checkpoints / agent_approvals / session_summaries
```

### 一次 agent 请求流程

```
POST /api/agents/<name>/chat
        │
        ▼
[1] 鉴权：Authorization: Bearer -> hub-server GET /api/auth/me
[2] RunStore.start(session_id)：已有 running -> 409 session_busy
[3] 追加 user 消息；thread_id = sessions.langgraph_thread_id
[4] LangGraph 图：
      prepare_context（memory 注入 + 上下文压缩）
        -> model（LLMGateway 适配器）
        -> execute_tools（写/破坏性工具先 interrupt）
             ├── 需要审批 -> 返回 status=requires_approval
             └── 不需要 -> 执行工具 -> 回到 model
[5] 事件写 agent_events；RunStore.finish；messages 追加 assistant
[6] 自动创建 checkpoint（消息/事件游标 + 简历/资源/摘要快照）
        │
        ▼
{run_id, session_id, status:"completed", reply, suggested_actions?}
{run_id, session_id, status:"requires_approval", approval}
```

审批决策端点用 `Command(resume=...)` 恢复同一 thread，返回同一结构（completed 或下一次审批）。

### 工具与编排流程

```
general agent（默认工具源）：
  RestMcpProxySource
    ├── GET  /api/tools               ──▶ tool-bridge ──▶ hub-server /mcp（发现 schema）
    └── POST /api/tools/<name>/call   ──▶ tool-bridge ──▶ hub-server /mcp（执行）

workspace 工具（默认关闭）：
  WorkspaceToolSource（sandbox facade，按任务 / 会话的工作区归属）
    └── POST http://sandbox:8000/v1/tools/<tool>（X-Sandbox-Token）
         └── sandbox 服务在工作区容器内执行 terminal / file_editor / glob / grep
              （容器：--network none、只读根、非 root、仅挂当前工作区目录）
         仅在 AGENT_WORKSPACE_TOOLS_ENABLED=true 且 agent 的 workspace_tools 启用时出现

planning 编排：
  planner（只读工具）
      │ delegate(agent=executor, task=...)
      ▼
  executor（可写工具，默认 deny delete_resume）
      │
      └── 同一 session / 同一 workspace
          events.agent = planner / executor
          events.parent_run_id = 父 run
  限制：深度 2、总模型调用 32、handoff 3
```

### 数据模型

```
workspaces 1 ─── N sessions       （每个用户一个不可删除的默认工作区）
    │
    └── 磁盘目录 <workspace_root>/<user_id>/workspaces/<workspace_id>

sessions 1 ─── N messages          （旧历史接口只读这张表）
    │
    ├── 1 ─── N agent_runs          （运行生命周期 / 取消 / 用量）
    │              │
    │              └── 1 ─── N agent_events   （完整事件流，id 递增）
    │
    └── 1 ─── N agent_files         （DB 版 FileStore，按会话隔离）
```

同一工作区的所有会话共享工作区文件与 sandbox 容器；`sessions.workspace_id` 为 NOT NULL
外键，删除工作区会级联删除其会话与相关数据。

更细的设计取舍、环境变量与运维方式见 [`docs/agent-framework.md`](docs/agent-framework.md)。
四个服务的 FastAPI/ASGI 实现约定（错误体、异步会话、线程池边界与测试写法）见
[`docs/async-service-migration.md`](docs/async-service-migration.md)。

## 认证方案

采用 **JWT Bearer 令牌**。MCP 官方授权规范把 MCP 服务端定义为"校验 Bearer 令牌的 OAuth 资源服务器"，
本项目的 `/mcp` 就是按这个角色实现的；用户系统采用业界通用的做法：

- **密码**：bcrypt 哈希后入库，不保存明文。
- **access token**：JWT（HS256），30 分钟过期。服务端不存状态，直接验签并检查过期，然后回库确认用户还在。
- **refresh token**：随机串，库里只存 SHA-256 哈希，14 天过期；每用一次就换新的，登出即撤销。
- **身份传递**：请求方带上 `Authorization: Bearer <access_token>`，Tool Bridge原样转发给Hub Server，
  Hub Server验签后识别出用户。订单工具按这个身份做数据隔离。

没有实现的部分：完整的 OAuth 授权服务器（授权码 + PKCE 登录跳转、`.well-known` 元数据发现、动态客户端注册）。
那是第三方 MCP 客户端让用户登录后接入时才需要的；到时接 Keycloak、Auth0、Authing 这类产品，
`/mcp` 改成校验它们签发的令牌即可（HS256 相应换成 RS256 / EdDSA + JWKS）。

## 快速开始

两种启动方式任选其一；两种方式的**首次配置**相同（见本节末尾）。

### 方式 A：Docker Compose（推荐，一条命令）

需要 Docker。PostgreSQL、三个后端、工作区沙箱、gateway 与前端都由 `deploy/docker-compose.yml` 编排。

```bash
cd deploy
cp .env.example .env      # 至少填 JWT_SECRET；DEEPSEEK_API_KEY 可留空
docker compose up -d --build
docker compose ps         # 等 db/hub-server/tool-bridge/sandbox/agent-runtime 变为 healthy
```

打开 `http://localhost:8080`（gateway 唯一入口），登录后可从顶栏进入 `/agents`。

- 启动顺序：`db` → 一次性 `migrate-hub-server` / `migrate-agent-runtime`（自动执行 Alembic）→
  `hub-server` / `tool-bridge` → `agent-runtime` / `sandbox`（并行）→ `gateway`。
- `sandbox` 需要访问宿主机 Docker（挂 `/var/run/docker.sock`）；工作区工具默认关闭时不创建任何工作区容器。
- **依赖或迁移有变化时必须加 `--build`**（例如 `requirements.txt` / Dockerfile 变更），
  否则旧镜像里可能缺新包。
- 服务组成、日志、停止方式见下方「Docker Compose 部署」。
- 模型配置优先在 `/settings` 页面完成；`DEEPSEEK_API_KEY` 只是未配置时的环境变量回退。

### 方式 B：本地三进程 + 前端

需要 Python 3.11+、Node.js、Docker（只用它跑 `db`）。

```bash
# 1) 依赖
uv sync
cd web-console && npm install && cd ..

# 2) 只起数据库
cd deploy && docker compose up -d db && cd ..

# 3) 迁移（新库、拉代码后、升级后都要执行）
uv run alembic -c hub-server/hub_server/alembic.ini upgrade head
uv run alembic -c agent-runtime/agent_runtime/alembic.ini upgrade head
```

**4) 准备一份固定的本地环境文件（只生成一次，不要每次重新生成）**：

```bash
if [ ! -f .env.local ]; then
  cat > .env.local <<EOF
JWT_SECRET=$(uv run python -c 'import secrets; print(secrets.token_hex(32))')
AGENT_RUNTIME_DATABASE_URL=postgresql+asyncpg://agent_hub:agent_hub_dev@127.0.0.1:5432/agent_runtime
# DEEPSEEK_API_KEY=sk-...   # 可选：不在 /settings 配置时的回退 Key
EOF
  chmod 600 .env.local
  grep -qxF '.env.local' .gitignore || printf '\n.env.local\n' >> .gitignore
fi
```

> **`JWT_SECRET` 必须固定**：模型配置里的 API Key 用它派生 Fernet 密钥加密；换掉后旧 Key 解不开，
> 需要去 `/settings` 重填一次 Key。三个服务里只有**Hub Server**需要它；Tool Bridge / Agent Runtime 不读。
> `if [ ! -f .env.local ]` 保证只在首次生成，不会覆盖已有值。
> **如果已经保存过模型配置**，请把当前在用的 `JWT_SECRET` 写进 `.env.local`（不要重新生成）；
> 若已经换了，去 `/settings` 重填一次 Key 即可。

三个终端（Hub Server / agent 先 source 同一份 `.env.local`；Tool Bridge不读它，直接起）：

```bash
# 终端 1：Hub Server（读 JWT_SECRET；ASGI/uvicorn，同时提供 /api 与 /mcp、/sse）
set -a; source .env.local; set +a
uv run uvicorn hub_server.asgi:app --host 0.0.0.0 --port 8001 --access-log

# 终端 2：Tool Bridge（默认 HUB_SERVER_MCP_URL 指向 127.0.0.1:8001/mcp）
uv run uvicorn tool_bridge.app:app --host 0.0.0.0 --port 8002 --workers 4 --access-log

# 终端 3：agent（读 AGENT_RUNTIME_DATABASE_URL；Key 可在 /settings 配）
set -a; source .env.local; set +a
uv run uvicorn agent_runtime.app:app --host 0.0.0.0 --port 8003 --workers 4 --access-log
```

前端（另开终端）：

```bash
cd web-console
npm run dev        # http://localhost:5173
# 从别的机器/容器访问时：
# npm run dev -- --host 0.0.0.0 --port 5173
```

浏览器 MCP / 自动化验收使用 3000 端口，给 gateway 增加一个端口映射即可：

```bash
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.browser.yml up -d gateway
# 浏览器访问 http://127.0.0.1:3000（8080 仍可用）
```

三个服务都用 uvicorn 启动；Windows 上同样可用上面的命令（uvicorn 原生支持）。
需要单进程调试时把 `--workers 4` 去掉即可。

数据库连接串：Hub Server `HUB_SERVER_DATABASE_URL`（默认连本机 `hub_server`），agent `AGENT_RUNTIME_DATABASE_URL`
（默认 `agent_runtime`）。

### 首次配置（两种方式相同）

1. 注册**第一个用户** → 自动成为管理员。
2. 点击右上角头像 → 「模型配置」进入 `/settings`：选供应商（DeepSeek / GLM / 自定义）→ 地址自动带出 →
   填 API Key → **测试连接并拉取模型** → 选模型 → 保存。
3. GLM 不支持思考等级（页面自动隐藏）；供应商 `/models` 不可用时用内置清单兜底。
4. 换供应商后保存必须重新填 Key（旧 Key 通常对新供应商无效）。
5. 打开 `/agents` 进入通用 agent 页：可切换 `chat` / `resume` / `general` / `planner` /
   `executor` / `planning`，每个 agent 的会话相互隔离；`/chat` 重定向到统一对话页 `/agents/chat`，`/resume` 保留独立简历工作台。

### Agent Runtime 说明

- **鉴权是透传的**：agent 自己不签发令牌，每个请求带上 `Authorization: Bearer <access_token>`，
  由 agent 去Hub Server `GET /api/auth/me` 换取用户信息，因此浏览器端把Hub Server 的令牌直接用于 8003 即可。
- **工具调用经Tool Bridge**：简历的保存/列表/取详情/删除都经Tool Bridge `POST /api/tools/<name>/call`
  转发到Hub Server，agent 不直连 Hub Server 的 `/mcp`。
- **模型配置**：优先用 `/settings` 保存的全局配置（存Hub Server 的库，单份）；未配置时回退
  环境变量 `DEEPSEEK_API_KEY` + `deepseek-chat`。每次请求按"全局配置 + 会话覆盖"解析
  （经Tool Bridge转发、5 秒内存缓存），保存后即时生效，无需重启。
- **没有可用 Key 时不阻断启动**：启动照常成功，首次聊天返回 502 `{"error": "llm_unavailable"}`，
  提示去 `/settings` 配置（这是"运行期可配"后的语义变化）。

#### 工作区存储与升级迁移

- **存储布局**：`<AGENT_WORKSPACE_ROOT>/<user_id>/workspaces/<workspace_id>`（0700）。
  同一工作区的所有会话共享该目录；单文件、工作区总字节与文件数配额按工作区计算。
- **Alembic 回填**：升级 `agent-runtime` 时，迁移会为有会话的每个用户创建默认工作区，
  并把已有 `sessions.workspace_id` 回填到默认工作区，对话历史保留；没有会话的用户由运行时懒创建。
- **旧目录不迁移、不读取**：本变更**不迁移**旧按会话目录 `<root>/<user_id>/<session_id>/`，
  新版本也没有兼容路径；升级后这些旧文件不会出现在任何工作区。仓库**不存在**旧文件迁移脚本。
  确认不再需要后，由运维手动备份/删除旧目录（清理脚本不会删除仍存在的用户工作区）。
- **回滚**：回滚应用并执行 Alembic downgrade（删除 `sessions.workspace_id` 与 `workspaces`）；
  旧按会话目录从未被改动，回滚后仍按旧路径存在。新工作区目录可保留，或由清理脚本回收孤儿目录。

### LangGraph agent 运行时（多 agent / 事件 / 编排）

Agent Runtime 使用 LangGraph `StateGraph` 作为统一执行模型；agent 由
"系统提示词 + 工具集 + 模型配置"声明，图状态由 Postgres checkpointer 持久化：

| preset | 说明 |
|---|---|
| `chat` / `resume` | 日常聊天与简历助手；可绑定知识库/技能；开启全局工作区开关后可读写工作区文件 |
| `general` | 动态发现Tool Bridge全部 MCP 工具，默认排除 `delete_resume` |
| `planner` / `executor` / `planning` | 只读规划、执行、planner→executor 编排 |

- 统一端点：`GET /api/agents`、`POST /api/agents/<name>/chat`、消息历史、会话模型覆盖、
  取消、事件回放、用量、checkpoint/回退、审批、上下文与 memory。
- 运行时由 LangGraph StateGraph + Postgres checkpointer 驱动；写/破坏性工具默认需要用户审批。
- 每次运行写 `agent_runs` / `agent_events`；`messages` 仍只存最终问答；成功运行后自动创建 checkpoint。
- **会话标题**：首轮成功运行后使用当前生效模型，根据首条用户消息与助手回复生成短标题（默认 ≤30 字符）；
  生成失败/超时会保留首条消息回退且不影响聊天响应。用户可手动改名（trim 后 1..80 字符），自动生成只在标题为空时写入，
  不会覆盖已有或手动标题。标题持久化在 `sessions.title`，旧会话无标题时继续使用首条消息回退；
  手动改名走 `PATCH /api/agents/<name>/chat/<sid>/title`（`{title}`，trim 后 1..80 字符）。
- **自动压缩**：上下文压缩只在下一次模型调用前按阈值自动执行，不提供手动压缩接口或按钮；
  上下文面板仅展示占用比例、摘要与「自动压缩」状态（`GET .../context` 仍可读取）。
- 工作区与 Terminal/FileEditor 工具默认关闭，详见 `docs/agent-framework.md`。
- **技能（Skill）**：用户在 `/skills` 上传 `SKILL.md` 或 zip，聊天、简历与 `/agents` 会话里可多选绑定；
  运行时把技能目录/正文注入 prompt，并提供 `load_skill` / `read_skill_file` 只读工具；
  共享技能由管理员发布，普通用户可复制。聊天/简历输入框开头输入 `/` 可快速选择技能。
  详见 [`docs/agent-framework.md`](docs/agent-framework.md)。
- **知识库/RAG**：用户在 `/knowledge` 多选上传 PDF、DOCX、Markdown、XLSX、CSV/TSV、HTML、JSON
  或纯文本；上传创建异步入库任务，独立 `kb-worker` 解析、切块并用 BGE-M3 向量化后写入 pgvector。
  聊天、简历与 `general` 会话绑定后通过 `search_knowledge` 检索并引用原文；知识库详情抽屉可直接
  输入关键词检索可读库片段（文件名、相似度、标题路径、正文）。`/knowledge/tasks` 任务中心
  可按状态/知识库/文件名筛选、分页、重试/取消和批量操作。embedding 服务是可选外部依赖，平台启动
  **不连接、不探测、不阻塞**；未配置/不可达时任务失败并记录原因，agent 与技能照常工作。
- 架构图、模块设计、请求流程、工具/编排流程见上文「总体架构」。
- 详细设计、环境变量、数据表与运维方式见 [`docs/agent-framework.md`](docs/agent-framework.md)。

#### 知识库文件格式与限制

| 类别 | 说明 |
|---|---|
| 支持 | PDF（文本层）、DOCX、Markdown、XLSX、CSV/TSV、HTML、JSON、`.txt`/`.log` 及常见代码/配置文件 |
| 不支持 | 图片、扫描件 OCR、音频/视频、压缩包、邮件、旧版 `.doc`/`.xls`、ODT/ODS/ODP |
| 限制 | 单文件 ≤20MB、≤5000 切块；PDF ≤500 页；Excel ≤50 sheet、每 sheet ≤2000 行/50 列；DOCX ≤20000 块 |
| 错误码 | `unsupported_file_type`、`legacy_format`、`no_text`、`parse_failed`、`chunk_limit`、`payload_too_large` |

- 扫描版 PDF 没有文本层时返回 `no_text`，需先 OCR 或转成文本。
- 异步入库：`POST /api/knowledge/bases/<id>/documents/jobs` 创建 queued 任务，`kb-worker` 用
    `FOR UPDATE SKIP LOCKED` 领取；单次最多 10 个文件、总 ≤20MB（`AGENT_KB_BATCH_*` 可调）。
- 兼容保留同步端点 `POST /api/knowledge/bases/<id>/documents`（单文件，脚本/旧客户端）。

#### 聊天 / 简历会话的知识库、技能与 `/` 触发

- 对话页与简历工作台都可在发送前多选知识库和技能：请求携带 `kb_ids` / `skill_ids`，按会话保存；
  重新打开会话时从 `/api/agents/<chat|resume>/chat/<sid>/resources` 恢复选中项。**不选择任何资源时
  发送空数组，清除该会话的资源绑定；行为与改动前一致**（普通聊天 / 普通简历助手）。
- 输入框开头（允许前导空白）输入 `/` 弹出当前可用技能并继续输入过滤；选中后该技能加入当前会话
  选择，发送时剥离 `/skill-name` 前缀并携带对应 `skill_ids`。未知的 `/xxx` 按普通文本原样发送；
  只有 `/skill-name` 而没有正文时提示“请在技能后输入问题”且不发送；多个技能请用技能多选面板
  （`/` 一次只添加一个）。
- 权限：直接检索（`POST /api/knowledge/search` 与详情抽屉）按 `can_read` 校验，管理员可检索他人
  私有库；聊天/简历会话绑定知识库按 `can_bind` 校验，只能绑定自己的或已发布的共享库，跨用户私有库
  返回 400。技能同理，只能绑定 active 的私有/共享技能。
- 降级：embedding 未配置或不可达时直接检索返回 503；会话内 `search_knowledge` 返回可读错误，
  普通对话与简历工具继续。

## 用户管理与模型配置（/users、/settings）

顶栏主航只保留对话 / 简历工作台 / 技能 / 知识库；点击右上角头像打开菜单，管理员可见「模型配置」「用户管理」「记忆」「退出登录」，普通用户看不到两个管理项，非管理员访问由路由守卫送回 `/agents/chat`。

**`/settings`（管理员）**——全局模型配置，单份存 PostgreSQL：

- **供应商下拉**：DeepSeek / GLM / 自定义。选 DeepSeek 或 GLM 时 `base_url` 自动填充并只读；
  选自定义可手填任意 OpenAI 兼容地址。切换供应商后需要重新填写 API Key（旧 Key 通常对新供应商无效）。
- **预设目录**：由后端单一来源提供（`/api/model-config/providers`），含显示名、默认地址、
  是否支持思考等级、内置模型清单；`provider` 随配置落库，历史配置按 `base_url` 推导。
- **测试连接并拉取模型**：请求 `{base_url}/models`；成功后才能从下拉框选模型，**未填 Key 时按钮禁用**。
  供应商返回 `401/403` 时提示"密钥无效或无权限"，**不兜底**；返回 `404/405` 或 `200` 空列表时，
  DeepSeek/GLM 使用内置模型清单兜底（页面提示"使用内置模型清单"）；网络失败/`5xx` 报错，不兜底。
- **上下文窗口**：由供应商 `/models` 返回的 `context_window` 自动获取并随模型选项保存；取不到时按
  已知模型/供应商预设兜底。设置页只读展示自动值，**不需要手动填写**。
- **模型列表持久化**：最终列表（实时或兜底）写入 `model_configs.model_options`，因此
  **非管理员用户、以及刷新页面之后**，会话切换控件仍能选到多个模型。
- **思考等级**：DeepSeek/自定义显示默认 / low / high / max；**GLM 不支持，页面隐藏**，
  保存与会话覆盖时清空，agent 侧也会强制不发送 `reasoning_effort`。
- 保存成功即对所有用户与新建会话生效

> 截图位：`docs/screenshots/settings.png`（待补）

**`/users`（管理员）**——用户列表、角色切换（user/admin）、删除用户（二次确认）。
不能改/删自己，且系统至少保留一个管理员。

> 截图位：`docs/screenshots/users.png`（待补）

**会话级覆盖**：对话页与简历页头部有"模型 / 思考"两个下拉（仅在全局配置已保存时显示）。
改动只写当前会话的覆盖（`PATCH .../model-config`），其他会话与全局配置不受影响；
"新建会话"回到全局值；尚未发消息（没有会话）时控件禁用。全局供应商不支持思考等级
（如 GLM）时，控件只显示模型选择。

**Key 的存储与回退**：

- API Key 用 Fernet 加密落库，密钥从 `JWT_SECRET` 的 SHA-256 派生；任何接口都不回传明文，
  管理页只显示前 4 位 + `****`。
- 从未在页面保存过配置（或配置缺 Key）时，agent 回退环境变量 `DEEPSEEK_API_KEY` + `deepseek-chat`。
- **轮换 `JWT_SECRET` 后旧 Key 解不开**：配置按"未设置"处理并回退环境变量，需要在 `/settings`
  重新保存一次 API Key（服务日志会提示解密失败）。
- `/api/model-config/current` 含明文 Key，只供 agent 经Tool Bridge内部读取。它要求有效用户令牌，
  但**不是浏览器接口**：Vite dev proxy / gateway 只暴露 `/api/model-config/options`（不含 Key），
  compose 也不发布 Hub Server / Tool Bridge 端口。不要把 `/current` 暴露到任何入口。
- 删除用户会级联删除Hub Server 库内的简历/令牌/订单；agent 库里的聊天会话不会被物理删除，
  但该用户令牌立即失效、会话不可访问（跨库清理需要服务间凭证，暂未实现）。

## 依赖与 requirements.txt

- 开发环境一律 `uv sync`（uv workspace：根 `pyproject.toml` 声明成员与 dev 依赖，`uv.lock` 锁定全部版本）。
- 各后端子项目目录下的 `requirements.txt` 由 `scripts/requirements.sh` 从 `uv.lock` 导出，
  带精确版本与哈希，**只给 Docker 构建用**（`pip install --require-hashes -r requirements.txt`，镜像里不装 uv）。
  依赖一变就重新运行脚本并一起提交，不要手改这些导出文件。

## 使用方式

### 1. 注册并登录（Hub Server）

第一个注册的用户是管理员，之后都是普通用户。

```bash
curl -X POST localhost:8001/api/auth/register -H 'Content-Type: application/json' \
     -d '{"username": "alice", "password": "password123"}'
curl -X POST localhost:8001/api/auth/login -H 'Content-Type: application/json' \
     -d '{"username": "alice", "password": "password123"}'
# {"access_token": "eyJ...", "token_type": "Bearer", "expires_in": 1800, "refresh_token": "...", "user": {...}}
```

### 2. 命令行（Tool Bridge）

`uv sync` 已把三个子项目以可编辑方式装进 `.venv`，命令行可直接执行：

```bash
uv run python -m tool_bridge.call register alice          # 注册
uv run python -m tool_bridge.call login alice             # 登录，令牌存在 ~/.agent_hub_tool_bridge_credentials.json
uv run python -m tool_bridge.call tools                   # 列出工具
uv run python -m tool_bridge.call call create_order amount=99.5 status=paid
uv run python -m tool_bridge.call call query_order order_id=1
uv run python -m tool_bridge.call call list_orders --json '{"status": "paid"}'
uv run python -m tool_bridge.call logout
```

access token 过期后会自动用 refresh token 续期。`--server` 指定Hub Server 的 MCP 地址。

### 3. REST 接口（Tool Bridge）

请求方必须带用户的 access token：

```bash
TOKEN=<上一步拿到的 access_token>
curl localhost:8002/api/tools -H "Authorization: Bearer $TOKEN"
curl -X POST localhost:8002/api/tools/create_order/call -H "Authorization: Bearer $TOKEN" \
     -H 'Content-Type: application/json' -d '{"amount": 99.5}'
```

Tool Bridge 的 `McpClient` 在进程内复用 MCP 会话：同步 `list_tools` / `call_tool` 按
`(MCP URL, sha256(token))` 复用已初始化的 `ClientSession`（每 token 默认一个、同一会话串行），
空闲超时或认证/网络/协议错误时关闭并在下次调用重建；不会自动重试工具调用。异步
`alist_tools` / `acall_tool` 不走池，每次新建会话。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `MCP_POOL_MAX_SESSIONS` | `100` | 单 worker 会话池上限；`0` 关闭复用（每次新建，回滚/排障开关） |
| `MCP_POOL_IDLE_SECONDS` | `300` | 空闲会话回收秒数 |
| `MCP_POOL_MAX_PER_TOKEN` | `1` | 每个 `(URL, token)` 的最大会话数；默认串行复用 |

每个 uvicorn worker 有独立的池，总连接数约为 `workers × MCP_POOL_MAX_SESSIONS`；池不跨
worker/进程共享。token 只以 SHA-256 哈希作为池键，不写入日志。

### 4. 直接调 MCP（任何 MCP 客户端）

MCP 服务同时提供两种传输，所有请求都必须带 `Authorization: Bearer <access_token>`：

| 传输 | 路径 | 说明 |
|---|---|---|
| Streamable HTTP | `POST /mcp` | 默认传输；Tool Bridge 使用它 |
| SSE | `GET /sse` + `POST /messages/` | 长连接事件流；`/messages/` 发送 JSON-RPC 请求 |

地址：

- 经 gateway（推荐给外部客户端）：`http://<主机>:8080/mcp`、`http://<主机>:8080/sse` + `/messages/`
- 直连 Hub Server（本地/排障）：`http://127.0.0.1:8001/mcp`、`/sse` + `/messages/`

能力：`tools`（订单/简历工具，名称、参数 schema 与结果不变）、`resources`、`prompts`，
以及 `progressToken` 进度通知（请求 `_meta.progressToken` 存在时至少发送开始/结束两条）。
缺少或无效 Bearer 令牌返回 HTTP 401 + `WWW-Authenticate: Bearer`（JSON-RPC error `-32001`）。

| 类型 | 名称 | 说明 |
|---|---|---|
| resource | `agent-hub://health` | 服务状态与工具数量 |
| resource | `agent-hub://users/me` | 当前用户 id/username/role |
| resource | `agent-hub://orders/{id}` | 当前用户订单；跨用户读取不泄漏内容 |
| resource | `agent-hub://resumes/{id}` | 当前用户简历；跨用户读取不泄漏内容 |
| prompt | `summarize-orders` | 参数 `status?`，生成订单总结提示 |
| prompt | `improve-resume` | 参数 `resume_id?` / `content?`，生成简历优化提示 |

用代码调时可以直接复用 Tool Bridge 里的 `tool_bridge.client.McpClient`（同步方法会复用
进程内会话池）：

```python
from tool_bridge.client import McpClient

client = McpClient("http://127.0.0.1:8001/mcp")
print(client.list_tools(token=TOKEN))
print(client.call_tool("list_orders", {"status": "paid"}, token=TOKEN))
```

## 接口清单

Hub Server：

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/auth/register` | 注册，`{username, password}` |
| POST | `/api/auth/login` | 登录，返回 access token 和 refresh token |
| POST | `/api/auth/refresh` | 用 refresh token 换一对新令牌，旧的作废 |
| POST | `/api/auth/logout` | 撤销 refresh token |
| GET | `/api/auth/me` | 当前用户信息 |
| POST | `/mcp` | MCP Streamable HTTP（JSON-RPC；Bearer 鉴权） |
| GET | `/sse` | MCP SSE 事件流（Bearer 鉴权；长连接） |
| POST | `/messages/` | MCP SSE 客户端消息入口（Bearer 鉴权） |
| GET | `/api/admin/users` | 管理员：用户列表（不含密码哈希） |
| PATCH | `/api/admin/users/<id>/role` | 管理员：改角色（user/admin） |
| DELETE | `/api/admin/users/<id>` | 管理员：删除用户（级联删令牌/订单/简历） |
| GET | `/api/admin/model-config` | 管理员：读取全局模型配置（Key 脱敏，含 provider） |
| POST | `/api/admin/model-config` | 管理员：保存配置（provider/base_url/model；`api_key` 空 = 保持旧值，换供应商需重填） |
| POST | `/api/admin/model-config/test` | 管理员：测试连接并拉取模型列表；`/models` 不可用时按预设兜底 |
| GET | `/api/model-config/providers` | 登录用户：供应商预设目录（DeepSeek/GLM/自定义，不含 Key） |
| GET | `/api/model-config/options` | 登录用户：模型/思考等级选项 + provider/supports_effort（不含 Key） |
| GET | `/api/model-config/current` | 内部：agent 经Tool Bridge读取生效配置（含明文 Key、provider/supports_effort，不从浏览器入口暴露） |
| GET | `/health` | 健康检查 |

MCP 工具：

| 工具 | 参数 | 说明 |
|---|---|---|
| `create_order` | `amount`，`status`（可选） | 创建订单，归属当前用户 |
| `list_orders` | `status`（可选），`limit`（可选） | 普通用户只看到自己的，管理员看到所有 |
| `query_order` | `order_id` | 只能查自己的（管理员除外） |
| `add` | `a`，`b` | 两数相加 |
| `save_resume` | `title`，`content` | 保存简历（Markdown 正文），同标题即更新，按用户隔离 |
| `list_resumes` | `limit`（可选） | 当前用户的简历列表（不含正文） |
| `get_resume` | `resume_id` | 取简历全文，只能取自己的（管理员除外） |
| `delete_resume` | `resume_id` | 删除简历，只能删自己的（管理员除外） |

MCP resources：`agent-hub://health`、`agent-hub://users/me`、`agent-hub://orders/{id}`、
`agent-hub://resumes/{id}`（后两者按用户归属校验）；MCP prompts：`summarize-orders`、
`improve-resume`。详细能力与传输见「使用方式 · 直接调 MCP」。

Tool Bridge：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/tools` | 列出工具 |
| POST | `/api/tools/<工具名>/call` | 请求体是工具参数；返回 `{"tool", "success", "data" | "error"}` |
| GET | `/health` | 健康检查 |

Agent Runtime技能接口：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET/POST | `/api/skills` | 技能列表 / 上传（multipart `file` = `.md`/`.zip`，或 JSON `{filename, content}`） |
| GET/PATCH/DELETE | `/api/skills/<id>` | 详情（含正文与文件清单）/ 元数据 / 删除 |
| GET | `/api/skills/<id>/files/<path>` | 读取 UTF-8 附属资源 |
| POST | `/api/skills/<id>/publish` | 管理员：发布共享副本 |
| POST | `/api/skills/<id>/fork` | 复制共享技能到当前用户私有库 |
| GET/PATCH | `/api/agents/<name>/chat/<sid>/resources` | 会话级资源绑定 `{skill_ids?, kb_ids?}` |

Agent Runtime知识库接口：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET/POST | `/api/knowledge/bases` | 知识库列表 / 创建（管理员可建共享） |
| GET/PATCH/DELETE | `/api/knowledge/bases/<id>` | 详情（含文档）/ 改名与启停 / 删除 |
| POST | `/api/knowledge/bases/<id>/documents/jobs` | 异步入库：multipart `files`（可多个），返回 202 `{jobs, skipped}`；批量数与总字节有上限 |
| POST | `/api/knowledge/bases/<id>/documents` | 兼容同步上传：multipart `file`，立即切块+embedding |
| DELETE | `/api/knowledge/bases/<id>/documents/<doc_id>` | 删除文档与切块 |
| GET | `/api/knowledge/jobs` | 任务列表：`status` / `kb_id` / `q` / `limit` / `offset`，返回 `{items,total,limit,offset}` |
| GET | `/api/knowledge/jobs/<job_id>` | 任务详情（进度、切块数、尝试次数、错误、取消标记） |
| POST | `/api/knowledge/jobs/<job_id>/retry` | 失败/取消任务重试；其他状态 409 |
| POST | `/api/knowledge/jobs/<job_id>/cancel` | queued 直接取消；running 置取消标记，由 worker 清理切块；终态 409 |
| POST | `/api/knowledge/bases/<id>/publish` | 管理员发布共享 |
| POST | `/api/knowledge/search` | 直接检索可读知识库：`{kb_ids, query, top_k?}`（`kb_ids` 非空，`top_k` 1-10，默认 `AGENT_KB_SEARCH_TOP_K`）；按相似度返回 `{chunks}`（含 `filename`、`heading_path`、`content`、`score` 等）；需 `can_read` 权限；embedding 未配置/不可用返回 503 |
| GET | `/api/knowledge/status` | embedding 是否已配置（不发起网络请求） |

出错时的约定：未带令牌或令牌失效返回 401；连不上Hub Server或Hub Server返回协议错误返回 502；
工具自身执行失败（如订单不存在）返回 200 且 `success: false`。

Agent Runtime（agent-runtime，所有接口除 `/health` 外都要求 `Authorization: Bearer <access_token>`）：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/agents` | 列出启用的 agent、工具名与能力 |
| POST | `/api/agents/<name>/chat` | 统一 run 入口：`{message, session_id?, workspace_id?, kb_ids?, skill_ids?}`；新会话缺省落默认工作区，已有会话的 `workspace_id` 必须一致；返回 `{run_id, session_id, status, reply?, approval?}` |
| GET | `/api/agents/<name>/chat/<sid>` | 会话元数据 `{session_id, agent, workspace_id, title, created_at, updated_at}`；`title` 优先为已存标题，缺失时回退首条用户消息 |
| PATCH | `/api/agents/<name>/chat/<sid>/workspace` | 移动会话到自己的工作区 `{workspace_id}` |
| PATCH | `/api/agents/<name>/chat/<sid>/title` | 手动重命名会话标题 `{title}`；trim 后 1..80 字符，非法 400，跨用户/不存在 404 |
| GET | `/api/agents/<name>/chat/<sid>/messages` | 会话消息历史 |
| GET / PATCH | `/api/agents/<name>/chat/<sid>/model-config` | 会话级模型/思考等级覆盖 |
| POST | `/api/agents/<name>/chat/<sid>/cancel` | 取消当前运行并结束待审批项 |
| GET | `/api/agents/<name>/chat/<sid>/events` | 事件回放（`after_id` / `limit`） |
| GET | `/api/agents/<name>/chat/<sid>/usage` | 会话 token/成本/耗时聚合 |
| GET / POST | `/api/agents/<name>/chat/<sid>/checkpoints` | 会话 checkpoint 列表 / 手动创建（`{label?}`） |
| POST | `/api/agents/<name>/chat/<sid>/checkpoints/<id>/restore` | 回退到 checkpoint（需 `confirm=true`） |
| GET | `/api/agents/<name>/chat/<sid>/approvals` | 待审批项（`?status=pending`） |
| POST | `/api/agents/<name>/chat/<sid>/approvals/<id>` | 审批决策 `{decision: approve|reject, reason?}`，恢复图并返回统一 run 结果 |
| GET | `/api/agents/<name>/chat/<sid>/context` | 上下文占用、阈值与 active 摘要；压缩在下一次模型调用前自动执行，无手动压缩接口 |
| GET / POST | `/api/memories` | 当前用户 memory 列表 / 手动新增 |
| PATCH / DELETE | `/api/memories/<id>` | 编辑/启停 / 删除 |
| GET / PATCH | `/api/memories/settings` | 记忆总开关 |
| GET | `/api/resume/list` | 当前用户简历列表，`?limit=<n>` 可选；返回 `{"success": true, "data": […]}` |
| GET | `/api/resume/<id>` | 简历全文；不存在或非本人返回 `{"success": false, "error": …}` |
| DELETE | `/api/resume/<id>` | 删除简历 |
| GET | `/health` | 健康检查（免鉴权） |

工作区接口（全部要求 Bearer 令牌，按所有者隔离；跨用户或管理员访问他人工作区一律 404，
管理员不因角色获得隐式访问）：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/workspaces` | 工作区列表，含 `is_default`、`session_count`、`bytes`、`file_count`；首次调用懒创建默认工作区 |
| POST | `/api/workspaces` | 创建 `{name}`；名称在用户内大小写不敏感唯一 |
| PATCH | `/api/workspaces/<id>` | 重命名 `{name}`（默认工作区也可改名） |
| DELETE | `/api/workspaces/<id>` | 永久删除，`confirm_name`（体或 query）必须匹配名称；默认工作区 409 |
| GET | `/api/workspaces/<id>/sessions?limit=&offset=` | 工作区会话列表，按 `updated_at desc`；含 `agent`、`title`、`message_count`；`title` 优先为已存 AI 标题，缺失时回退首条用户消息 |
| GET | `/api/workspaces/<id>/files?path=` | 目录列表 `{entries, truncated, usage}`，默认根目录 |
| POST | `/api/workspaces/<id>/files?path=` | multipart `files` 上传一个或多个文件到 `path` 目录 |
| GET | `/api/workspaces/<id>/files/content?path=` | 下载文件（附件 + `nosniff`） |
| DELETE | `/api/workspaces/<id>/files?path=&recursive=` | 删除文件/目录；非空目录需 `recursive=true` |

工作区错误码：`workspace_not_found`（404）、`workspace_name_conflict`（400）、
`workspace_name_invalid`（400）、`workspace_mismatch`（400）、`default_workspace_undeletable`（409）、
`workspace_confirm_mismatch`（400）、`workspace_quota_exceeded`（413）、`workspace_path_invalid`（400）。
错误体统一为 `{"detail": {"code": ..., "message": ...}}`。

出错约定沿用上面的 401 / 502；DeepSeek 调用失败返回 502 `{"error": "llm_unavailable"}`；
访问他人的会话或工作区一律 404（不区分"不存在"与"非本人"）。

## 新增一个工具

在 `hub-server/hub_server/orders.py` 里照着写一个带类型注解的函数即可，入参 schema 会自动生成：

```python
@tool(description="给订单备注")
def remark_order(order_id: int, note: str) -> dict: ...
```

参数类型支持 `int`、`float`、`bool`、`str`、`list`、`dict`。在函数里用 `current_user()` 取当前用户，
抛 `ToolError` 表示业务失败。有默认值的参数是可选参数。

## 数据库

- PostgreSQL 17 + pgvector，由 `deploy/docker-compose.yml` 的 `db` 服务提供
  （镜像 `pgvector/pgvector:pg17`，`127.0.0.1:5432`，数据放命名卷；与 `postgres:17`
  同主版本，换镜像不丢数据；知识库 RAG 需要 `vector` 扩展）。
  Hub Server用 `hub_server` 库；`deploy/postgres/init/01-create-agent-runtime-db.sql` 会在首次初始化时额外建出
  `agent_runtime` 库（给 Agent Runtime）。
- 表结构由 Alembic 管理（`hub-server/hub_server/alembic.ini` + `alembic/`），应用启动不再建表，
  只检查 `alembic_version` 表存在，没有就报错退出，提示先执行迁移。
- 改了模型后用 `uv run alembic -c hub-server/hub_server/alembic.ini revision --autogenerate -m "…"`
  生成迁移，人工检查后提交；连接串可用 `-x url=…` 覆盖（其次 `HUB_SERVER_DATABASE_URL` 环境变量，最后默认值）。

## 环境变量

| 变量 | 服务 | 默认值 | 说明 |
|---|---|---|---|
| `JWT_SECRET` | Hub Server | 无（未设置则每个进程随机） | 签名密钥，至少 32 字节。本地放 `.env.local`、Compose 放 `deploy/.env`；**必须固定**，否则各 worker/重启后互不认可令牌。模型 Key 的 Fernet 密钥由它派生，**更换后需在 `/settings` 重存 Key** |
| `HUB_SERVER_DATABASE_URL` | Hub Server | `postgresql+asyncpg://agent_hub:agent_hub_dev@127.0.0.1:5432/hub_server` | SQLAlchemy 异步连接串 |
| `HUB_SERVER_MCP_URL` | Tool Bridge | `http://127.0.0.1:8001/mcp` | Hub Server 的 MCP 地址 |
| `MCP_POOL_MAX_SESSIONS` | Tool Bridge | `100` | 单 worker 进程内 MCP 会话池上限；`0` = 关闭复用（每次新建，回滚/排障开关） |
| `MCP_POOL_IDLE_SECONDS` | Tool Bridge | `300` | 池内空闲会话回收秒数；超过后关闭、下次调用重建 |
| `MCP_POOL_MAX_PER_TOKEN` | Tool Bridge | `1` | 每个 `(MCP URL, token)` 的最大会话数；默认同一 token 串行复用 |
| `TOOL_BRIDGE_CREDENTIALS` | Tool Bridge（命令行） | `~/.agent_hub_tool_bridge_credentials.json` | 命令行保存令牌的文件 |
| `TEST_DATABASE_URL` | 测试 | `postgresql://agent_hub:agent_hub_dev@127.0.0.1:5432/postgres` | conftest 建库/删库用的管理连接串 |
| `AGENT_RUNTIME_DATABASE_URL` | Agent Runtime | `postgresql+asyncpg://agent_hub:agent_hub_dev@127.0.0.1:5432/agent_runtime` | agent 库的 SQLAlchemy 连接串 |
| `DEEPSEEK_API_KEY` | Agent Runtime | 无 | 未在 `/settings` 保存模型配置时的回退 Key（模型回退 `deepseek-chat`）；未配置也能启动，首次聊天返回 502 提示去配置 |
| `PROVIDER_PRESET_BASE_URLS` | Hub Server | 无 | JSON，覆盖预设供应商的 base_url（测试/代理用，如 `{"glm":"http://127.0.0.1:9099"}`）；生产无需设置 |
| `TOOL_BRIDGE_URL` | Agent Runtime | `http://127.0.0.1:8002` | Tool Bridge 的 REST 地址（agent 的工具调用都发到这里） |
| `HUB_SERVER_URL` | Agent Runtime | `http://127.0.0.1:8001` | Hub Server 地址（agent 透传鉴权时调 `/api/auth/me`） |
| `AGENT_WORKSPACE_ROOT` | Agent Runtime | `/tmp/agent-hub-workspaces` | 工作区根目录，布局 `<user_id>/workspaces/<workspace_id>`；compose 挂命名卷 |
| `AGENT_WORKSPACE_TOOLS_ENABLED` | Agent Runtime | `false` | 是否向模型暴露 Terminal/FileEditor/Glob/Grep；开启后由 sandbox 容器执行 |
| `AGENT_WORKSPACE_SANDBOX_URL` | Agent Runtime | 无（compose 为 `http://sandbox:8000`） | sandbox 内部工具 API 地址；启用工作区工具时必须配置 |
| `AGENT_WORKSPACE_SANDBOX_TOKEN` | Agent Runtime | 无 | 内部服务令牌，须与 sandbox 的 `SANDBOX_TOKEN` 一致 |
| `AGENT_WORKSPACE_SANDBOX_TIMEOUT` | Agent Runtime | `30` | 调用 sandbox 内部 API 的 HTTP 超时（秒） |
| `SANDBOX_TOKEN` | Sandbox | `change-me-in-production`（compose） | sandbox 内部服务令牌；生产必须改成随机值 |
| `SANDBOX_IMAGE` | Sandbox | `agent-hub-sandbox:local` | 工作区容器固定镜像 |
| `WORKSPACE_VOLUME` | Sandbox | `agent-hub_agent-runtime-workspaces` | 工作区命名卷名（按 `(user_id, workspace_id)` 挂子目录） |
| `SANDBOX_MAX_CONTAINERS` | Sandbox | `20` | 同时存在的工作区容器上限，超出按 LRU 回收 |
| `SANDBOX_IDLE_SECONDS` | Sandbox | `900` | 容器空闲回收时间（秒） |
| `SANDBOX_MEMORY_MB` | Sandbox | `256` | 每个工作区容器内存上限（MB） |
| `SANDBOX_CPUS` | Sandbox | `1` | 每个工作区容器 CPU 上限 |
| `SANDBOX_PIDS_LIMIT` | Sandbox | `128` | 每个工作区容器进程数上限 |
| `SANDBOX_EXEC_TIMEOUT` | Sandbox | `30` | 单次命令/工具执行超时（秒） |
| `SANDBOX_OUTPUT_LIMIT` | Sandbox | `65536` | 命令输出截断字节数 |
| `AGENT_APPROVAL_TIMEOUT` | Agent Runtime | `600` | 工具审批等待超时（秒）；超时按拒绝恢复图并继续 |
| `AGENT_APPROVAL_TOKEN_KEY` | Agent Runtime | 空（回退 `JWT_SECRET`） | 审批等待期间保存用户令牌的 Fernet 加密密钥；决策/超时后清除 |
| `AGENT_MEMORY_ENABLED` | Agent Runtime | `true` | 是否允许 memory 注入与提炼的总开关（用户可在页面关闭） |
| `AGENT_MEMORY_EXTRACTION_ENABLED` | Agent Runtime | `true` | 是否在成功 run 后后台提炼 memory |
| `AGENT_CONTEXT_WINDOW` | Agent Runtime | 空 | 覆盖模型上下文窗口（token）；为空时用模型配置/供应商预设/保守默认值 |
| `AGENT_SESSION_TITLE_ENABLED` | Agent Runtime | `true` | 首轮成功后是否自动生成会话标题；关闭时不调用标题模型，回退与手动改名仍可用 |
| `AGENT_SESSION_TITLE_MAX_CHARS` | Agent Runtime | `30` | 自动生成标题的最大字符数（≥1）；手动改名固定允许 1..80 字符 |
| `AGENT_SESSION_TITLE_TIMEOUT` | Agent Runtime | `10` | 标题生成调用超时（秒，≥1）；超时保留回退标题，不影响聊天响应 |
| `AGENT_RETENTION_DAYS` | Agent Runtime | `30` | 运行/事件/文件/过期会话数据的保留天数；不删除仍存在的用户工作区 |
| `AGENT_MAX_TOTAL_LLM_CALLS` | Agent Runtime | `32` | 单次编排的总模型调用上限 |
| `AGENT_MAX_HANDOFFS` | Agent Runtime | `3` | 单次编排 handoff 上限 |
| `AGENT_MAX_SESSION_SKILLS` | Agent Runtime | `10` | 单会话最多绑定技能数 |
| `AGENT_SKILL_INLINE_BYTES` | Agent Runtime | `16384` | 技能正文内联 prompt 的字节预算；`0` = 全部按需 `load_skill` |
| `AGENT_EMBEDDING_BASE_URL` | Agent Runtime | 空 | 可选 embedding 地址（如 `http://ollama:11434/v1`）；空 = 知识库不可用，不阻塞启动 |
| `AGENT_EMBEDDING_MODEL` | Agent Runtime | `bge-m3` | embedding 模型名 |
| `AGENT_EMBEDDING_DIM` | Agent Runtime | `1024` | BGE-M3 向量维度 |
| `AGENT_MAX_SESSION_KBS` | Agent Runtime | `5` | 单会话最多绑定知识库数 |
| `AGENT_KB_CHUNK_CHARS` | Agent Runtime | `800` | 切块字符数 |
| `AGENT_KB_SEARCH_TOP_K` | Agent Runtime | `5` | 默认检索片段数 |
| `AGENT_KB_SEARCH_MIN_SCORE` | Agent Runtime | `0.2` | 余弦相似度阈值 |
| `AGENT_KB_MAX_DOCUMENT_BYTES` | Agent Runtime | `20971520` | 单文档上限（20MB） |
| `AGENT_KB_MAX_CHUNKS` | Agent Runtime | `5000` | 单文档切块上限 |
| `AGENT_KB_PDF_MAX_PAGES` | Agent Runtime | `500` | PDF 页数上限 |
| `AGENT_KB_SHEET_MAX_ROWS` | Agent Runtime | `2000` | 每 sheet / 表格行数上限 |
| `AGENT_KB_SHEET_MAX_COLS` | Agent Runtime | `50` | 每行/列上限 |
| `AGENT_KB_MAX_SHEETS` | Agent Runtime | `50` | 单工作簿 sheet 数上限 |
| `AGENT_KB_DOCX_MAX_BLOCKS` | Agent Runtime | `20000` | Word 段落/表格块上限 |
| `AGENT_KB_BATCH_MAX_FILES` | Agent Runtime | `10` | 单次异步入库最多文件数 |
| `AGENT_KB_BATCH_MAX_BYTES` | Agent Runtime | `20971520` | 单次异步入库总字节上限（20MB） |
| `AGENT_KB_WORKER_POLL_SECONDS` | Agent Runtime | `2` | worker 空队列轮询间隔 |
| `AGENT_KB_JOB_STALE_SECONDS` | Agent Runtime | `1800` | running 任务超过该秒数视为超时并失败 |

> 本地开发推荐把 `JWT_SECRET`、`AGENT_RUNTIME_DATABASE_URL`（可选 `DEEPSEEK_API_KEY`）放进仓库根目录的
> `.env.local`（已 gitignore），每个终端启动前 `set -a; source .env.local; set +a`。
> 一次性生成、不要每次重新生成，原因见「快速开始 · 方式 B」。

## 代码检查（pre-commit）

新机器 / 新 clone 首次安装（`.git/hooks/` 是本地的，不随仓库分发，每个 clone 都要执行一次）：

```bash
uv sync
uv run pre-commit install                    # 写入本仓库的 .git/hooks/pre-commit
uv run pre-commit install --install-hooks    # 可选：提前下载钩子环境
```

安装后 `git commit` 会自动触发钩子（只检查本次 staged 的文件）。手动全量检查：

```bash
uv run pre-commit run --all-files
```

- 钩子：基础文件卫生、`ruff check --fix`、`ruff format`、`mypy`。
- `mypy` 通过 `uv run mypy` 使用项目环境，需先 `uv sync` 且 `uv` 在 PATH 中。
- CI 不需要 install，直接 `uv run pre-commit run --all-files`。
- 单独运行：`uv run ruff check .`、`uv run mypy`。
- 规则配置在根 `pyproject.toml` 的 `[tool.ruff]` / `[tool.mypy]`；Alembic 生成迁移不参与 ruff/基础钩子。
- 紧急情况可 `git commit --no-verify` 跳过，但不建议。

## 测试

```bash
uv run pytest    # 需要先起 db：cd deploy && docker compose up -d db
```

650+ 个用例：认证与用户系统、管理员用户管理、模型配置存储/拉取/供应商预设与会话覆盖、
工具注册、MCP 端点的 JSON-RPC 行为与标准 MCP 传输（Streamable HTTP / SSE）、resources、
prompts、进度通知与 401、Tool Bridge MCP 会话池（复用/TTL/LRU/错误回收/并发/token 隔离）、
agent 服务（含数据库弹性回归、生产配置路径回归、MCP 客户端的代理环境隔离）、集成测试
（把 Hub Server 真正跑起来，用 Tool Bridge 的客户端、REST 服务和命令行去调用），
以及 agent 服务的应用、聊天端点、简历端点、DeepSeek 封装与 PostgreSQL 存储用例，
外加一条贯穿三个后端的端到端集成测试（`tests/test_agent_integration.py`：
Hub Server + Tool Bridge 真跑在随机端口，agent 用 FastAPI ASGI 测试客户端，DeepSeek 用假实现，
覆盖注册登录 → 透传鉴权 → 两轮聊天 → 简历保存/查询/删除 → 用户隔离）。
`tests/test_agent_config_runtime.py` 不注入 fake，专门覆盖"全局配置 → 会话覆盖 → LLM 调用"
的生产接线（曾漏测导致真实聊天 500）。每个用例使用独立的 PostgreSQL 数据库
（conftest 建库、迁移到 head、用完删除），互不共用状态。

工作区沙箱用例覆盖容器参数、`--network none`、只读根/非 root、路径逃逸、
资源限制、按工作区隔离（同工作区共享、跨工作区不可见）与 sandbox 故障降级。
工作区用例还覆盖默认工作区、会话回填/移动、工作区 CRUD、文件配额/路径安全、删除级联，
以及清理脚本不删除仍存在的工作区目录。

新增的 agent 运行用例覆盖：pydantic 模型/事件、LangGraph 图运行时、litellm 与 OpenAI 兼容网关、
REST 工具源、checkpoint/回退与状态复制、审批 interrupt/resume 与超时、memory 提炼/注入、
上下文压缩、运行/事件/FileStore 持久化与迁移、取消/回放/用量、工作区路径安全与配额、
Terminal/FileEditor/Glob/Grep、编排 delegate/handoff、统一 API 与 general agent 真实
Tool Bridge 链路、过期数据清理；知识库异步入库的任务创建/去重/分页权限/失败重试/取消/stale/多 worker 领取（`tests/test_knowledge_jobs.py`）。

## 目录结构

```
agent-hub/
├── hub-server/              Hub Server（uv workspace 成员）
│   ├── pyproject.toml
│   ├── requirements.txt     由 scripts/requirements.sh 从 uv.lock 导出，只给 Docker 用
│   └── hub_server/
│       ├── app.py           应用入口：FastAPI 工厂、配置、路由注册与启动自检
│       ├── asgi.py          uvicorn 入口：同一进程提供 MCP + FastAPI /api、/health
│       ├── auth.py          用户系统、JWT 签发与校验、/api/auth/*
│       ├── extensions.py    异步引擎、Session 工厂与 DeclarativeBase
│       ├── models.py        ORM 模型（users / refresh_tokens / orders）
│       ├── alembic.ini      Alembic 配置（script_location 用 %(here)s 定位）
│       ├── alembic/         迁移环境与版本文件
│       ├── mcp_app.py       标准 MCP：Streamable HTTP/SSE、tools/resources/prompts、Bearer 鉴权
│       ├── tools.py         工具注册表
│       └── orders.py        订单工具
├── tool-bridge/              Tool Bridge（uv workspace 成员）
│   ├── pyproject.toml
│   ├── requirements.txt     同上，导出产物
│   └── tool_bridge/
│       ├── app.py           REST 服务：校验令牌格式后转发
│       ├── client.py        MCP 客户端封装（基于官方 mcp SDK）
│       ├── pool.py          MCP 会话池（按 URL+token 哈希复用，TTL/LRU）
│       └── call.py          命令行
├── sandbox/                 工作区沙箱服务（uv workspace 成员）：按工作区容器编排与内部工具 API
│   ├── Dockerfile           工作区容器镜像（bash/coreutils/grep/find/python3 + workspace_ops.py）
│   └── ...
├── agent-runtime/                   Agent Runtime（uv workspace 成员）：聊天与简历 agent
│   ├── Dockerfile
│   ├── pyproject.toml
│   ├── requirements.txt     同上，导出产物
│   └── agent_runtime/
│       ├── app.py           agent 应用入口（JWT 透传鉴权 + 统一 run 响应 + 新能力路由）
│       ├── agents.py        agent 注册表（chat/resume/general/planning）
│       ├── framework/       LangGraph 图运行时（图/模型适配/工具/编排/持久化）
│       ├── approvals/       工具审批状态机、API、超时 sweeper
│       ├── checkpoints/     checkpoint、回退与简历快照
│       ├── context/         模型感知预算、工具清理、结构化摘要
│       ├── memory/          LangGraph Store memory、提炼与管理 API
│       ├── graph_persistence.py  checkpointer/store 生命周期
│       ├── setup_langgraph.py    部署迁移：LangGraph 表初始化
│       ├── skills/          用户技能：包解析/存储/提示词/load_skill 工具
│       ├── knowledge/       知识库/RAG：jobs 任务、文档入库、pgvector 检索、search_knowledge
│       ├── kb_worker.py     异步入库 worker（python -m agent_runtime.kb_worker）
│       ├── deepseek.py      DeepSeek 客户端封装（OpenAI 兼容协议）
│       ├── mcp_tools.py     Tool Bridge REST 工具代理（call_mcp_tool）
│       ├── history.py       会话与消息存储（PostgreSQL）
│       ├── models.py        ORM：会话/消息/运行/事件/文件/checkpoint/审批/摘要
│       ├── alembic.ini      Agent Runtime自己的 Alembic 配置
│       └── alembic/         Agent Runtime迁移环境与版本文件
├── gateway/                 nginx 网关：静态/SPA + /api 与 MCP（/mcp、/sse、/messages/）反向代理（唯一入口）
│   ├── Dockerfile           多阶段：构建 web-console/ 静态产物 → nginx runtime
│   └── nginx/               配置模板与启动检查脚本
├── web-console/                Vue 3 前端源码（Vite + Pinia + vue-router，详见 web-console/README.md）
│   └── src/                 页面（登录/聊天/简历工作台/知识库/入库任务）、Pinia store、API 封装
├── deploy/                  docker-compose.yml（全套服务）、docker-compose.embedding.yml（可选 GPU 向量化）、.env.example、postgres 初始化脚本
├── scripts/requirements.sh  从 uv.lock 导出各子项目 requirements.txt
├── tests/                   全部测试（uv workspace 下统一放在仓库根）
├── docs/                    设计文档（含 agent-framework.md）与开发计划
├── .pre-commit-config.yaml 提交前钩子（ruff / ruff-format / mypy）
├── pyproject.toml           workspace 定义与 dev 依赖
├── uv.lock
└── README.md
```

## Docker Compose 部署

> 一键启动见「快速开始 · 方式 A」；本节是服务组成与运维细节。

整套应用（PostgreSQL + 三个后端 + sandbox + gateway + 知识库 worker）用 `deploy/` 下的一条命令起：

```bash
cd deploy
cp .env.example .env      # 至少填好 JWT_SECRET（密钥不入库）；DEEPSEEK_API_KEY 可选，也可启动后在 /settings 配置
docker compose up -d --build
```

然后访问 `http://localhost:8080`（前端，整套应用的唯一入口）。

- 首次启动会自动执行两个库的 Alembic 迁移（`migrate-hub-server` / `migrate-agent-runtime`）。
- `requirements.txt`、Dockerfile 或依赖有变化时必须加 `--build`，否则旧镜像可能缺新包。
- 注册第一个用户（管理员）后，进 `/settings` 配置模型供应商与 API Key，再打开 `/agents` 试用。
- **受限网络构建前端**：gateway 镜像里的 npm 阶段如果需要代理或私有源，可给 gateway 构建传
  `NODE_USE_ENV_PROXY=1`、`PROXY_CA_CERT_B64`（自签名代理 CA）与
  `NPM_REGISTRY=https://registry.npmjs.org/`；普通环境使用默认 `npm ci` 即可。
  受限网络可手动构建 gateway 后再启动：

```bash
docker build --network=host \
  --build-arg HTTP_PROXY="$HTTP_PROXY" \
  --build-arg HTTPS_PROXY="$HTTPS_PROXY" \
  --build-arg NO_PROXY="$NO_PROXY" \
  --build-arg NODE_USE_ENV_PROXY=1 \
  --build-arg PROXY_CA_CERT_B64="$PROXY_CA_CERT_B64" \
  --build-arg NPM_REGISTRY=https://registry.npmjs.org/ \
  -t agent-hub-gateway:local -f gateway/Dockerfile .
cd deploy && docker compose up -d --no-build gateway
```

服务组成：

| 服务 | 说明 | 宿主机端口 |
|---|---|---|
| `db` | PostgreSQL 17，两个库：`hub_server`（Hub Server）、`agent_runtime`（Agent Runtime） | 127.0.0.1:5432 |
| `migrate-hub-server` / `migrate-agent-runtime` | 一次性服务：启动前把两个库分别 Alembic 迁移到 head | — |
| `hub-server` | Hub Server（ASGI/uvicorn）：MCP 服务端（Streamable HTTP/SSE）+ 用户系统 | 不开放 |
| `tool-bridge` | Tool Bridge：调用 MCP 的一方，进程内复用 MCP 会话 | 不开放 |
| `agent-runtime` | Agent Runtime：自研 agent 运行时（chat / resume / general / planner / executor / planning） | 不开放 |
| `sandbox` | 工作区沙箱：按 `(user_id, workspace_id)` 创建/复用隔离容器执行工作区工具；唯一挂载 Docker socket 的服务 | 不开放 |
| `kb-worker` | 知识库异步入库 worker（同 Agent Runtime 镜像，`python -m agent_runtime.kb_worker`） | 不开放 |
| `gateway` | 网关：nginx 托管前端静态产物并反向代理 `/api`（含 `/agents` 页面）与 MCP（`/mcp`、`/sse`、`/messages/`） | 8080 |

后端只在 compose 网络内通过服务名互访（容器内都是 8000）；`/api/auth/*`、`/api/admin/*`
与 `/api/model-config/options`、`/api/model-config/providers` 由 gateway/nginx 转给 `hub-server`，
其余 `/api` 转给 `agent-runtime`。
`/api/model-config/current`（含明文 Key）只在内部链路使用，不从浏览器入口暴露。

Hub Server 以 ASGI/uvicorn（`uvicorn hub_server.asgi:app`）运行，同一 8000 端口提供 MCP
（`/mcp`、`/sse`、`/messages/`）与 FastAPI `/api`、`/health`。gateway/nginx 对 MCP 路径关闭
`proxy_buffering`/缓存并把读写超时放大到 3600s（SSE 长连接）；MCP 客户端可经 gateway
`http://<主机>:8080/mcp` 访问，或本地直连 Hub Server `:8001/mcp`。
数据放在命名卷 `db-data` 里，首次初始化时 `deploy/postgres/init/` 下的脚本会建出
`agent_runtime` 库；agent 工作区放在命名卷 `agent-runtime-workspaces`（挂到 agent-runtime
容器 `/data/workspaces`，默认不启用工作区工具）。启用后 sandbox 按
`volume-subpath=<user_id>/workspaces/<workspace_id>` 只把当前工作区目录挂进工作区容器，
同工作区的会话共享挂载，其他工作区不可见。

`sandbox` 与 `agent-runtime` 独立启动；sandbox 不可达时工作区工具返回错误，聊天/知识库/技能继续。
**升级顺序**：先升级 `sandbox`（要求请求携带 `workspace_id`），再升级 `agent-runtime`（发送它）；
sandbox 只接受工作区作用域，不保留旧会话作用域，滚动升级窗口内旧 agent 的工作区工具会失败，
不会回退到进程内执行。`sandbox` 不向宿主机发布端口，只允许 compose 网络内
携带 `X-Sandbox-Token` 的请求；它挂载 `/var/run/docker.sock` 以创建工作区容器，这是高权限接口
（等同于宿主机 Docker 控制权），只应在受信任的宿主机部署。`agent-runtime` 本身不持有 Docker socket。

知识库上传链路：单文件 ≤20MB、批量 ≤10 文件/20MB，gateway nginx `client_max_body_size 25m`、
`proxy_read_timeout` / `proxy_send_timeout` 300s。异步入库由 `kb-worker` 执行，页面只创建任务；
worker 启动失败或 embedding 未配置不会阻塞 `gateway`/`agent-runtime` 启动，任务会进入 failed 并记录原因。
常用运维：

```bash
docker compose build agent-runtime kb-worker
docker compose up -d kb-worker
docker compose logs -f --tail=50 kb-worker
```

### 可选：BGE-M3 embedding（NVIDIA GPU）

知识库/RAG 使用独立的 BGE-M3 embedding 服务。它是**可选依赖**：平台启动不连接、
不探测、不阻塞；没有 GPU 或服务不可达时，同步接口返回 503、异步入库任务置 failed，Agent Runtime / 技能照常工作。

前置条件：宿主机有 NVIDIA 驱动和 NVIDIA Container Toolkit，且：

```bash
docker run --rm --gpus all nvidia/cuda:12.4.0-base-ubuntu22.04 nvidia-smi
```

启动 embedding 服务（与主 compose 叠加，服务名 `ollama`）：

```bash
cd deploy
docker compose -f docker-compose.yml -f docker-compose.embedding.yml up -d
docker compose exec ollama ollama pull bge-m3
docker compose exec ollama sh -c \
  'curl -s http://127.0.0.1:11434/v1/embeddings -H "Content-Type: application/json" \
   -d "{\"model\":\"bge-m3\",\"input\":\"测试\"}" | head -c 200'
```

> 注意：`ollama` 只定义在 `docker-compose.embedding.yml`。如果只对主 compose 执行
> `docker compose up -d --remove-orphans`，它会被当作孤儿容器删除；请始终带两个 `-f` 启动，
> 或避免对主 compose 使用 `--remove-orphans`。

- 默认 `OLLAMA_KEEP_ALIVE=-1`，模型常驻显存（BGE-M3 Q8 约 400MB）。
- 官方 Ollama 源在某些网络下会把 Cloudflare R2 重定向解析成非公网地址；可改用 HF GGUF 导入：

```bash
curl -L -o /tmp/bge-m3-Q8_0.gguf \
  https://huggingface.co/gpustack/bge-m3-GGUF/resolve/main/bge-m3-Q8_0.gguf
docker compose cp /tmp/bge-m3-Q8_0.gguf ollama:/tmp/bge-m3-Q8_0.gguf
docker compose exec ollama sh -c \
  'printf "FROM /tmp/bge-m3-Q8_0.gguf\n" > /tmp/Modelfile && ollama create bge-m3 -f /tmp/Modelfile'
```

- 容器内地址：`http://ollama:11434/v1`；`AGENT_EMBEDDING_MODEL=bge-m3`、`AGENT_EMBEDDING_DIM=1024`。
- 首次请求会加载模型（约几十秒），之后为毫秒级；知识库客户端需要给首次调用留足超时。

常用操作（都在 `deploy/` 下执行）：

```bash
docker compose up -d db                        # 只起数据库（本地开发/跑测试用）
docker compose logs -f hub-server tool-bridge agent-runtime gateway # 看日志（后端均为 uvicorn）
docker compose down                            # 停止并删除容器（数据卷保留）
docker compose down -v                         # 连数据卷一起删（清空全部数据）

# 只改 agent 时：重建并重启 agent-runtime
docker compose build agent-runtime && docker compose up -d agent-runtime
docker compose logs -f agent-runtime

# 健康检查（容器内）
docker compose exec -T agent-runtime python -c \
  "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/health').read())"
```

清理过期 agent 数据（宿主机能访问 5432 时）：

```bash
# 在仓库根执行；先加 --dry-run 只看将删除的路径
AGENT_RUNTIME_DATABASE_URL='postgresql+asyncpg://agent_hub:agent_hub_dev@127.0.0.1:5432/agent_runtime' \
AGENT_RETENTION_DAYS=30 \
uv run python scripts/cleanup_agent_data.py --dry-run

# 确认后去掉 --dry-run 实际删除
AGENT_RUNTIME_DATABASE_URL='postgresql+asyncpg://agent_hub:agent_hub_dev@127.0.0.1:5432/agent_runtime' \
AGENT_RETENTION_DAYS=30 \
uv run python scripts/cleanup_agent_data.py
```

- 脚本**不再删除仍存在的用户工作区目录**，无论目录 mtime 多旧；只清理：
  已不在 `workspaces` 表中且超过保留期的孤儿工作区目录 `<root>/<user>/workspaces/<id>`，
  以及超过保留期且数据库会话已不存在的旧按会话目录（过期会话数据）。
- 数据库中的过期运行/事件/FileStore 文件仍由 `purge_older_than` 处理；`--dry-run`
  同时报告数据库与文件系统的计划操作，但不修改任何数据。
- 旧按会话目录（`<root>/<user>/<session_id>/`）不属于任何现有工作区，脚本只在“会话已不存在
  且超过保留期”时才会回收；需要保留或立即清理时由运维手动备份/删除。

> compose 的工作区在命名卷 `agent-runtime-workspaces` 内；脚本默认清理
> `AGENT_WORKSPACE_ROOT` 指向的宿主机目录。要清理容器卷内工作区，需把
> `AGENT_WORKSPACE_ROOT` 指向可访问的宿主机路径，或在容器内运行同一脚本。

## 已知限制

- Tool Bridge 的 MCP 会话池按 uvicorn worker 隔离：`--workers N` 时总连接数约为
  `N × MCP_POOL_MAX_SESSIONS`，不跨 worker/进程共享；高频调用横向扩容时注意上游连接上限。
  `MCP_POOL_MAX_SESSIONS=0` 可关闭复用（每次新建连接），用于回滚或排障。
- 用户系统是演示规模：没有登录限流、邮箱验证、找回密码；生产环境令牌必须走 HTTPS。
- 工作区工具（Terminal / FileEditor / Glob / Grep）**默认关闭**，由
  `AGENT_WORKSPACE_TOOLS_ENABLED` 与 agent 的 `workspace_tools` 双重控制；chat/resume 也可按配置启用。
  开启后不再在 agent-runtime 进程内执行，而是由 `sandbox` 服务在按 `(user_id, workspace_id)` 创建/复用的
  隔离容器内执行：`--network none`（无网络）、只读根文件系统 + tmpfs、非 root、cap-drop、
  no-new-privileges，并限制 pids/内存/CPU/超时/输出；容器只挂当前工作区目录，不能访问其他
  工作区或宿主文件系统。仍需注意：`sandbox` 服务挂载 `/var/run/docker.sock`（高权限），且这是
  单机 Docker 容器隔离，不是 VM/Firecracker 级多租户隔离；生产启用前应完成网络/文件系统/
  资源隔离的安全验证。关闭时 sandbox 不创建任何工作区容器。
- 工作区文件浏览（列表/上传/下载/删除）不依赖工作区工具开关；开关关闭时 agent 只是没有
  Terminal/FileEditor/Glob/Grep，用户仍可在侧栏管理工作区文件。
- `agent_events` / `agent_runs` / `agent_files` 会持续增长，需按 `AGENT_RETENTION_DAYS`
  定期运行 `scripts/cleanup_agent_data.py`；清理不会删除仍存在的用户工作区目录。
- 技能包里的 `scripts/` 只作为文本资源保存，**不会执行**；技能正文属于用户上传内容，
  共享技能仅由管理员发布，普通用户只能绑定自己的或已发布的共享技能。
- 聊天消息与简历正文会发送到 DeepSeek 的第三方 API（`https://api.deepseek.com`），
  由此产生的内容与费用自担；不要在对话里粘贴敏感个人信息，或自行换成内网模型
  （替换点在 `agent-runtime/agent_runtime/deepseek.py`）。
- 图片仅支持受信任引用：工作区图片用 `![说明](workspace:/相对路径)`、作品图用 `![说明](asset://<id>)`，由前端解析为短期签名 URL；外部图片 URL、data URI、表单、样式等标签仍会被前端移除（DOMPurify FORBID_TAGS），简历正文以纯文本排版展示。简历照片由工作台上传，不通过聊天正文设置。
- 知识库检索是纯向量 top-k（pgvector 余弦相似度，`top_k` 1-10），没有 rerank、混合检索或 OCR；
  片段质量取决于切块和 BGE-M3，且只返回 `ready` 文档。embedding 不可用时直接检索返回 503，
  聊天/简历的 `search_knowledge` 会报错并降级为不检索。
- 聊天/简历的知识库与技能绑定是会话级的：`/skill` 只把技能加入当前会话选择（一次一个），
  多技能请用多选面板；`/` 只在输入开头解析，未知 `/xxx` 按普通文本发送。
