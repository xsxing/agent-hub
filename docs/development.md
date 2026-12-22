# 开发指南

本文覆盖依赖管理、代码检查、测试、扩展新工具与仓库目录结构。本地启动步骤见仓库根 [`README.md`](../README.md#快速开始)；服务实现约定见 [`async-service-migration.md`](async-service-migration.md)；Agent Runtime 内部设计见 [`agent-framework.md`](agent-framework.md)。

## 依赖与 requirements.txt

- 开发环境一律 `uv sync`（uv workspace：根 `pyproject.toml` 声明成员与 dev 依赖，`uv.lock` 锁定全部版本）。
- 各后端子项目目录下的 `requirements.txt` 由 `scripts/requirements.sh` 从 `uv.lock` 导出，带精确版本与哈希，**只给 Docker 构建用**（`pip install --require-hashes -r requirements.txt`，镜像里不装 uv）。依赖一变就重新运行脚本并一起提交，不要手改这些导出文件。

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

- 钩子：基础文件卫生、`ruff check --fix`、`ruff format`、`mypy`、`basedpyright`。
- `mypy` / `basedpyright` 通过 `uv run` 使用项目环境，需先 `uv sync` 且 `uv` 在 PATH 中。
- CI 不需要 install，直接 `uv run pre-commit run --all-files`。
- 单独运行：`uv run ruff check .`、`uv run mypy`、`uv run basedpyright`。
- 规则配置在根 `pyproject.toml` 的 `[tool.ruff]` / `[tool.mypy]` / `[tool.basedpyright]`；Alembic 生成迁移不参与 ruff/基础钩子。
- `basedpyright` 使用 `standard` 模式检查四个后端包（`hub-server`、`tool-bridge`、`agent-runtime`、`sandbox`），与 `mypy` 并行；CI 中任一检查失败都会阻断构建。
- 紧急情况可 `git commit --no-verify` 跳过，但不建议。

## 测试

```bash
uv run pytest    # 需要先起 db：cd deploy && docker compose up -d db
```

1600+ 个用例：认证与用户系统、管理员用户管理、模型配置存储/拉取/供应商预设与会话覆盖、工具注册、MCP 端点的 JSON-RPC 行为与标准 MCP 传输（Streamable HTTP / SSE）、resources、prompts、进度通知与 401、Tool Bridge MCP 会话池（复用/TTL/LRU/错误回收/并发/token 隔离）、agent 服务（含数据库弹性回归、生产配置路径回归、MCP 客户端的代理环境隔离）、集成测试（把 Hub Server 真正跑起来，用 Tool Bridge 的客户端、REST 服务和命令行去调用），以及 agent 服务的应用、聊天端点、简历端点、DeepSeek 封装与 PostgreSQL 存储用例，外加一条贯穿三个后端的端到端集成测试（`tests/test_agent_integration.py`：Hub Server + Tool Bridge 真跑在随机端口，agent 用 FastAPI ASGI 测试客户端，DeepSeek 用假实现，覆盖注册登录 → 透传鉴权 → 两轮聊天 → 简历保存/查询/删除 → 用户隔离）。`tests/test_agent_config_runtime.py` 不注入 fake，专门覆盖“全局配置 → 会话覆盖 → LLM 调用”的生产接线（曾漏测导致真实聊天 500）。每个用例使用独立的 PostgreSQL 数据库（conftest 建库、迁移到 head、用完删除），互不共用状态。

工作区沙箱用例覆盖容器参数、`--network none`、只读根/非 root、路径逃逸、资源限制、按工作区隔离（同工作区共享、跨工作区不可见）与 sandbox 故障降级。工作区用例还覆盖默认工作区、会话回填/移动、工作区 CRUD、文件配额/路径安全、删除级联，以及清理脚本不删除仍存在的工作区目录。

新增的 agent 运行用例覆盖：pydantic 模型/事件、LangGraph 图运行时、litellm 与 OpenAI 兼容网关、REST 工具源、checkpoint/回退与状态复制、审批 interrupt/resume 与超时、memory 提炼/注入、上下文压缩、运行/事件/FileStore 持久化与迁移、取消/回放/用量、工作区路径安全与配额、Terminal/FileEditor/Glob/Grep、编排 delegate/handoff、统一 API 与 general agent 真实 Tool Bridge 链路、过期数据清理；知识库异步入库的任务创建/去重/分页权限/失败重试/取消/stale/多 worker 领取（`tests/test_knowledge_jobs.py`）；消息级会话引用（`tests/test_agent_session_refs.py`）、运行中补充要求（`tests/test_agent_steering.py`）、知识库未答问题关注（`tests/test_kb_answer_followups.py`）与点踩反馈回归用例（`tests/test_feedback_regression.py`）。

## 前端流式调试（chat / resume）

聊天页与简历页默认调用 `POST /api/agents/<name>/chat/stream` 消费 SSE；同步端点 `POST /api/agents/<name>/chat` 仍保留。前端实现位置：

- `web-console/src/sse.js`：增量 SSE 解析器（按空行分帧、多行 `data:` 拼接、忽略 `:` 心跳、坏 JSON 返回 `parseError` 而不断流）。
- `web-console/src/api/agent.js` 的 `streamAgentMessage(agent, sessionId, message, extra, {signal, onEvent})`：`fetch` + `AbortController`，非 2xx 时按普通 JSON 错误体抛出带 `status` 的 `ApiError`。
- `web-console/src/composables/useConversation.js`：`delta` 追加助手气泡、`tool_status` 维护 `activeTool`、`approval` 复用审批卡片、`done` 复用完成收尾、`error` 保留部分文本；`cancelStream()` 中止读取并调用既有取消接口。

事件序列（`event: <name>` + `data: <json>`）：

| 事件 | 数据 | 说明 |
| --- | --- | --- |
| `meta` | `{run_id, session_id}` | 首个数据事件，前端据此提前获得会话 id |
| `delta` | `{agent, text}` | 助手文本增量 |
| `tool_status` | `{agent, tool, phase: "start"\|"end", ok?}` | 工具开始/结束 |
| `reasoning` | `{agent, text}` | 思考内容增量（与正文分离） |
| `usage` | 会话累计用量快照 | 每次模型调用后推送 |
| `approval` | `{run_id, session_id, status: "requires_approval", approval}` | 终止帧，展示审批卡片 |
| `steering_applied` | `{session_id, run_id, agent, steering_id, content, step}` | 运行中补充要求生效 |
| `done` | `{run_id, session_id, status: "completed", reply, suggested_actions?}` | 终止帧 |
| `error` | `{code, message}` | 终止帧，保留已产生文本 |

调试步骤：

1. `cd web-console && npm run dev`（Vite 默认 5173；现有 `/api` 代理默认透传 SSE，无需改后端或 nginx）。
2. 浏览器 DevTools → Network → 选中 `chat/stream` 请求 → Response / EventStream 面板，确认 `delta` 逐帧到达而不是一次性出现；工具执行时界面出现“正在执行 <tool>…”并在结束/审批/完成时消失。
3. 也可用 curl 直连 Vite 代理观察分帧（token 取浏览器 localStorage `hub_server_auth` 的 `accessToken`，不要提交到仓库）：

```bash
TOKEN="<accessToken>"
curl -N -X POST http://localhost:5173/api/agents/chat/chat/stream \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Accept: text/event-stream" \
  -d '{"message":"你好"}'
```

取消与重试语义：点击“取消”会 `AbortController.abort()` 并调用 `POST .../cancel`，已渲染的部分回复保留；流式请求在产生任何文本前返回 404 且存在本地 session id 时，会清空会话并去掉 `session_id` 重试一次（与同步发送一致）。

前端测试：`cd web-console && npm test`（包含 `src/sse.test.js` 的分帧/多行数据/注释/坏 JSON/跨 chunk 用例，以及 `useConversation` 流式状态迁移用例）；`npm run build` 校验构建。

## 新增一个工具

在 `hub-server/hub_server/orders.py` 里照着写一个带类型注解的函数即可，入参 schema 会自动生成：

```python
@tool(description="给订单备注")
def remark_order(order_id: int, note: str) -> dict: ...
```

参数类型支持 `int`、`float`、`bool`、`str`、`list`、`dict`。在函数里用 `current_user()` 取当前用户，抛 `ToolError` 表示业务失败。有默认值的参数是可选参数。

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
│       ├── agents.py        agent 注册表（chat/resume/general/planner/executor/planning）
│       ├── framework/       LangGraph 图运行时（图/模型适配/工具/编排/持久化）
│       ├── approvals/       工具审批状态机、API、超时 sweeper
│       ├── checkpoints/     checkpoint、回退与简历快照
│       ├── context/         模型感知预算、工具清理、结构化摘要
│       ├── memory/          LangGraph Store memory、提炼与管理 API
│       ├── graph_persistence.py  checkpointer/store 生命周期
│       ├── setup_langgraph.py    部署迁移：LangGraph 表初始化
│       ├── skills/          用户技能：包解析/存储/提示词/load_skill 工具
│       ├── knowledge/       知识库/RAG：jobs 任务、文档入库、pgvector 检索、search_knowledge、followups
│       ├── steering.py      运行中补充要求存储（pending/applied/withdrawn/unapplied）
│       ├── kb_worker.py     异步入库 worker（python -m agent_runtime.kb_worker）
│       ├── deepseek.py      DeepSeek 客户端封装（OpenAI 兼容协议）
│       ├── mcp_tools.py     Tool Bridge REST 工具代理（call_mcp_tool）
│       ├── history.py       会话与消息存储（PostgreSQL）
│       ├── models.py        ORM：会话/消息/运行/事件/文件/checkpoint/审批/摘要/反馈/配额/提示词/分享/补充要求
│       ├── alembic.ini      Agent Runtime 自己的 Alembic 配置
│       └── alembic/         Agent Runtime 迁移环境与版本文件
├── gateway/                 nginx 网关：静态/SPA + /api 与 MCP（/mcp、/sse、/messages/）反向代理（唯一入口）
│   ├── Dockerfile           多阶段：构建 web-console/ 静态产物 → nginx runtime
│   └── nginx/               配置模板与启动检查脚本
├── web-console/             Vue 3 前端源码（Vite + Pinia + vue-router，详见 web-console/README.md）
│   └── src/                 页面（登录/聊天/简历工作台/知识库/入库任务/反馈回归用例等）、Pinia store、API 封装
├── deploy/                  docker-compose.yml（全套服务）、docker-compose.embedding.yml（可选 GPU 向量化）、.env.example、postgres 初始化脚本
├── docs/                    设计、接口、运维与开发文档（architecture.md / api-reference.md / operations.md / development.md / agent-framework.md）
├── openspec/                规格与变更提案（specs、changes）
├── scripts/requirements.sh  从 uv.lock 导出各子项目 requirements.txt
├── tests/                   全部测试（uv workspace 下统一放在仓库根）
├── .pre-commit-config.yaml 提交前钩子（ruff / ruff-format / mypy / basedpyright）
├── pyproject.toml           workspace 定义与 dev 依赖
├── uv.lock
└── README.md
```
