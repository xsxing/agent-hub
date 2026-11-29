# Design

## Context

- Agent Runtime（`agent-runtime/agent_runtime/`）是 Flask 同步服务，gunicorn 2 worker x 4 thread，PostgreSQL 存 `sessions` / `messages`，每个请求经Tool Bridge读取全局模型配置，工具调用经Tool Bridge REST 转发到Hub Server MCP。
- 现有能力：`/api/chat` 无工具聊天、`/api/resume/chat` 带工具循环的简历助手，`suggested_actions` 由"最终文本 + 执行过的工具名"推导。
- 现有约束：JWT 透传鉴权（agent 不签发令牌）、工具默认经Tool Bridge、旧接口与 219 个测试必须保持通过、`create_app(deepseek=...)` 是测试注入缝。
- 动机与范围见 `proposal.md`；本设计只讨论实现方式。

## Goals / Non-Goals

**Goals:**

- 用 pydantic v2 定义 Action / Observation / Event / ToolSpec / AgentSpec，提供可复用的 agent 循环与事件流。
- 把 chat / resume 迁移为声明式 preset，新增 general、planner、executor；旧端点行为不变。
- 完整事件持久化、FileStore 抽象、会话恢复 / 回放 / 取消，跨 worker 安全。
- 每会话 workspace 与 Terminal / FileEditor / Glob / Grep 内置工具，默认关闭、可审计。
- 基于 litellm 的模型网关，保留现有供应商/模型/思考等级覆盖与错误映射。
- fastmcp 作为可选 MCP 工具源；默认仍走Tool Bridge。
- Planner / Executor 编排与 delegate / handoff。
- 前端新增通用 agent 入口，现有聊天、简历页面不动。

**Non-Goals:**

- 不实现 OpenHands SDK 的 API 兼容层，不引入 `openhands-sdk`。
- 不实现 Docker / Kubernetes 每会话沙箱；P2 先用进程内 workspace jail，容器隔离另开 change。
- 不改变 JWT / 用户体系，不实现 MCP OAuth 授权服务器。
- 不实现多租户计费、配额后台、组织级策略。
- v1 不做完整的 OpenHands 式 skills/plugins 市场。
- 不把Hub Server / Tool Bridge改造成 fastmcp 服务端；Hub Server的 JSON-RPC 实现保持现状。

## Decisions

### D1. 框架目录与分层

新增包 `agent-runtime/agent_runtime/framework/`，与 Flask/ORM 解耦：

```
agent-runtime/agent_runtime/
├── framework/
│   ├── models.py         # pydantic: Action / Observation / Event / ToolSpec / AgentSpec / AgentResult
│   ├── agent.py          # 通用循环 run()
│   ├── tools.py          # ToolSource 协议、注册表、执行、静态/REST/fastmcp/workspace 工具源
│   ├── llm.py            # LLMGateway 协议 + litellm 实现 + 错误映射
│   ├── persistence.py    # EventStore、RunStore、FileStore、会话锁/取消
│   ├── workspace.py      # Workspace 管理与内置工具
│   ├── orchestration.py  # delegate / handoff / planner-executor workflow
│   └── presets/
│       ├── chat.py       # 无工具
│       ├── resume.py     # 简历工具
│       ├── general.py    # 全量 MCP 工具（排除删除类，见 D4）
│       └── planning.py   # planner / executor
├── agents.py             # AGENTS 注册表 + 兼容旧 kind
├── app.py                # Flask 端点，薄封装
├── chat_agent.py         # 兼容层：build_messages / SYSTEM_PROMPT
├── resume_agent.py       # 兼容层：run() -> framework
└── ...
```

**选择理由**：包边界避免 `app.py` 继续膨胀；`framework` 不 import Flask/SQLAlchemy，便于单测。备选是扁平模块（文件更少，但职责混杂），放弃。

### D2. pydantic 模型层

- 统一使用 pydantic v2 `BaseModel`，`ConfigDict(extra="forbid")`，所有事件可 `model_dump(mode="json")` 落库。
- `Action`：`tool_name`、`arguments: dict`、`tool_call_id`。
- `Observation`：`ok: bool`、`text: str`、`data: Any | None`。
- `Event` 判别联合：`kind` 为 `user_message | assistant_message | tool_call | tool_result | error | finish | handoff`；公共字段 `id`（持久化后回填）、`session_id`、`run_id`、`agent`、`created_at`。
- `AgentSpec`：`name`、`title`、`description`、`system_prompt`、`tools: ToolBinding`、`max_loops`、`history_limit`、`temperature`、`suggest_actions`、`workspace_tools`。
- `AgentResult`：`reply`、`executed_tools`、`events`、`stop_reason`（`completed | loop_cap | cancelled | error | handoff`）、`metrics`、`handoff_to`。
- **安全**：事件 payload 不写入令牌、API Key、请求头；工具参数可能含敏感内容，按现有 `messages` 的可见性处理（仅本人可读）。

### D3. 通用循环与会话并发

`run(agent, history_rows, message, gateway, tool_ctx, event_sink, cancel_check) -> AgentResult`：

1. 构造 messages：system + 最近 `history_limit` 条 user/assistant + 本次消息（沿用 `chat_agent.build_messages` 的规则）。
2. 循环最多 `max_loops` 次：
   - 调 `gateway.chat(messages, tools=[spec...])`；
   - 无 tool_calls → 结束（`completed`），记录 assistant_message；
   - 有 tool_calls → 逐条发 `tool_call` 事件、执行工具、发 `tool_result`，把 assistant tool_calls 与 tool 消息回填后继续；
   - 每步检查取消标记（DB 轮询，见 D6）。
3. 达到上限后再调一次；仍要求工具则返回固定中文提示（`loop_cap`），与现有语义一致。
4. `executed_tools` 只统计真正发出过代理请求的合法工具，供 `suggested_actions` 使用。
5. 事件通过 `event_sink` 实时落库/回调；循环结束后由 app 追加 `messages` 的 user/assistant 两条，保持旧历史接口契约。

**并发**：同一 session 同时只允许一个运行中的 run。用 `agent_runs` 的部分唯一索引（`session_id WHERE status='running'`）实现；第二个请求返回 `409 session_busy`。不持有长事务，不依赖单 worker。

**取消**：`POST /api/agents/<name>/chat/<sid>/cancel` 更新 `agent_runs.cancel_requested=true`；运行中的循环在每个 LLM/工具步骤前查库。取消后返回部分回复并标注 `stop_reason="cancelled"`。

### D4. 工具抽象与工具源

```python
class ToolSource(Protocol):
    def list_specs(self, ctx: ToolContext) -> list[ToolSpec]: ...
    def execute(self, spec: ToolSpec, arguments: dict, ctx: ToolContext) -> Observation: ...
```

- `ToolSpec`：`name`、`description`、`parameters`（JSON Schema）、`source`、`destructive`。OpenAI function 定义由 `ToolSpec.to_openai()` 统一生成。
- `ToolContext`：`token`、`mcp_client_url`、`mcp_server_url`、`user_id`、`session_id`、`agent_name`、`workspace`、`cancel_check`。**令牌只存在于请求期上下文，不进入 AgentSpec、不落库、不写日志。**
- 工具源：
  - `StaticToolSource`：简历工具，schema 写死，现有测试无网络依赖。
  - `RestMcpProxySource`（默认）：`GET /api/tools` 发现 schema（按 origin 缓存 60s），`POST /api/tools/<name>/call` 执行；沿用 `ToolProxyError` / `ToolAuthError` 分类。
  - `FastMcpSource`（可选）：`fastmcp.Client` 直连Hub Server `/mcp`，Bearer 头；由 `AGENT_MCP_DIRECT=1` 开启，明确绕过Tool Bridge，仅在演示/排障使用。
  - `WorkspaceToolSource`：Terminal / FileEditor / Glob / Grep，见 D7。
  - `DelegationToolSource`：delegate / handoff，见 D8。
- `ToolBinding`：`sources: list[ToolSource]` + `allow: set[str] | None` + `deny: set[str]`；解析后过滤、去重、按名称排序，保证 prompt 稳定。
- **破坏性工具**：`delete_resume` 标记 `destructive=True`；`general` preset 默认 deny 它，管理员可通过 preset 配置放开。系统提示要求删除前确认；服务端仍按用户隔离兜底。
- 执行失败语义：业务失败 → `Observation(ok=False, text=原因)`，让模型自纠；传输/认证失败 → 抛 `ToolTransportError` / `ToolAuthError`，app 映射 502 / 401，与现有行为一致。

### D5. 模型网关（litellm）

- `LLMGateway` 协议：`chat(messages, tools, config) -> LLMResponse`；`LLMResponse` 含 `content`、`tool_calls`、`usage`、`cost`、`latency_ms`。
- `LitellmGateway` 实现：
  - provider 映射：`deepseek` → `deepseek/<model>`；`glm` 与 `custom` → `openai/<model>` + `api_base`（GLM 是 OpenAI 兼容地址）。映射表集中在 `llm.py`，可用环境变量覆盖前缀。
  - `reasoning_effort`：仅当 `supports_effort` 为真且值在 `low/high/max` 时下发；GLM 强制不下发，沿用现有规则。
  - 工具调用：OpenAI 格式 `tools` + `tool_choice="auto"`；解析 `tool_calls`，参数非法 JSON 抛 `api` 类错误。
  - 错误映射：`AuthenticationError → auth`、连接类 → `network`、其余 → `api`；保留 `DeepseekError` 作为别名，现有测试与 502 映射不变。
  - 指标：从 `response.usage` 取 token；成本优先 `litellm.completion_cost`，失败则只记 token；耗时用单调时钟。
- **兼容兜底**：保留现有 `OpenAICompatibleGateway`（openai SDK 直连）作为 `LLMGateway` 的第二实现；若 litellm 与现有 `openai==3.60.0` / `httpx2` 冲突，可先切兜底，不阻塞 P0。测试注入改为注入 `LLMGateway`，`create_app(deepseek=...)` 保留别名适配旧 fake。
- 流式：`stream=True` 时网关逐块产出 delta；P1 增加 SSE 端点，P0 仍返回完整 JSON。

### D6. 持久化、FileStore 与恢复

新增表（Alembic 迁移，全部 additive）：

| 表 | 关键列 | 用途 |
|---|---|---|
| `agent_runs` | `id uuid pk`、`session_id`、`agent`、`status`、`cancel_requested`、`started_at`、`finished_at`、`metrics jsonb` | 运行状态、并发锁、取消、指标 |
| `agent_events` | `id bigserial pk`、`session_id`、`run_id`、`agent`、`kind`、`payload jsonb`、`created_at` | 完整事件流；`id` 即会话内顺序 |
| `agent_files` | `id uuid pk`、`session_id`、`path`、`content bytea`、`content_type`、`size`、`updated_at` | DB 版 FileStore |
| `agent_session_seq` | 不需要 | 用 `agent_events.id` 全局递增即可，避免额外序列表 |

- 部分唯一索引：`CREATE UNIQUE INDEX ... ON agent_runs(session_id) WHERE status='running'`。
- `EventStore`：`append(event)`、`list(session_id, after_id, limit)`；`RunStore`：`start`、`finish`、`request_cancel`、`is_cancelled`、`usage(session_id)`。
- `FileStore` 协议：`read/write/list/delete/exists`；实现 `DbFileStore`（默认，多 worker 一致）与 `LocalFileStore`（开发/单机）。用途：workspace 文件持久化、会话快照；不存密钥。
- **恢复**：`GET /api/agents/<name>/chat/<sid>/events?after_id=N&limit=M` 返回本人事件；`agent_events` 可完整回放。LLM 上下文仍从 `messages` 重建（有界、与旧行为一致），不默认把全部工具事件塞回上下文，避免 token 爆炸。
- **保留策略**：`AGENT_RETENTION_DAYS`（默认 30）与清理脚本 `scripts/cleanup_agent_data.py`；v1 不做自动定时任务，部署侧按需调度。
- **兼容**：`sessions` / `messages` 结构不变；旧历史接口只读 `messages`。工具中间消息只进 `agent_events`。

### D7. Workspace 与内置工具

- 根目录：`AGENT_WORKSPACE_ROOT`（开发默认 `/tmp/agent-hub-workspaces`，compose 挂命名卷 `/data/workspaces`）；会话目录 `<root>/<user_id>/<session_id>`，权限 0700。
- 路径安全：`Path.resolve()` 后必须位于会话根内；拒绝绝对路径、`..`、跨根符号链接；文件大小上限 1 MiB、单会话 20 MiB、文件数上限 1000。
- `TerminalTool`：`/bin/bash -lc`，cwd 固定会话根；环境白名单（PATH/HOME/LANG/TERM，不含任何令牌或数据库 URL）；超时 30s；输出截断 64 KiB；`resource.setrlimit` 限制 CPU/内存/文件大小/进程数。**不做网络隔离**，在文档与 spec 中明确。
- `FileEditorTool`：view/create/str_replace/insert，UTF-8，路径与大小校验。
- `GlobTool` / `GrepTool`：纯 Python 实现，限定 workspace，忽略 `.git` 等目录，结果上限 100 条。
- **开关**：`AGENT_WORKSPACE_TOOLS_ENABLED=false` 为默认；即使开启，preset 也必须显式 `workspace_tools=True`（general/planner/executor 可配，chat/resume 永不启用）。管理员通过环境变量控制，不改数据库。
- **审计**：每次终端执行写 `tool_call` / `tool_result` 事件（记录命令、退出码、截断标记），不记录环境变量值。

### D8. 多 agent 编排

- `delegate` 工具：参数 `{agent, task}`；在**同一 session、同一 workspace** 启动子 run，`depth+1`，子事件带 `agent` 与 `parent_run_id`；返回子 agent 最终文本作为 observation。限制：最大深度 2、单次会话总 LLM 调用 32 次。
- `handoff` 工具：当前 agent 结束并把控制权交给目标 agent；运行时返回 `handoff_to`，orchestrator 以同一 messages 继续目标 agent，最多 3 次 handoff。
- Planner / Executor：`planning` preset 先用只读工具产出计划，再通过 `delegate` 调 `executor` 执行；`/api/agents/planning/chat` 的 `reply` 是最终执行结果，`events` 含计划阶段。只读工具包括 `list_resumes`、`get_resume`、workspace 的 view/glob/grep（若启用）。
- 成本控制：编排层统计总 token/调用次数，超限返回 `loop_cap` 类错误，不无限递归。

### D9. API 与兼容

新增（全部要求 Bearer，用户隔离）：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/agents` | 列出启用 agent（name/title/description/tools），不含提示词 |
| POST | `/api/agents/<name>/chat` | `{message, session_id?}` → `{session_id, reply, suggested_actions?, stop_reason, usage?}` |
| GET | `/api/agents/<name>/chat/<sid>/messages` | 与旧接口同形 |
| GET/PATCH | `/api/agents/<name>/chat/<sid>/model-config` | 会话级 model/effort 覆盖 |
| POST | `/api/agents/<name>/chat/<sid>/cancel` | 取消当前 run |
| GET | `/api/agents/<name>/chat/<sid>/events` | 事件回放，`after_id` / `limit` |
| GET | `/api/agents/<name>/chat/<sid>/usage` | 聚合 token/成本/耗时 |

- 旧端点保留：`/api/chat` → `chat` preset，`/api/resume/chat` → `resume` preset，响应形状不变；resume 继续带 `suggested_actions`。
- `sessions.kind` 直接存 agent 名；旧 "chat"/"resume" 继续合法。未知/禁用 agent 返回 404；运行中冲突 409。
- 错误码沿用：401 未认证、502 LLM/MCP 不可用、404 会话不存在/非本人、400 参数错误。

### D10. 前端

- 新增 `/agents/:name?` 路由与 `AgentView.vue`，复用 `useConversation`；顶栏新增"助手"入口。
- 页面顶部下拉从 `GET /api/agents` 加载；切换 agent 时新建/恢复对应 localStorage key 的会话。
- `SessionModelControls` 增加通用路径构造（`kind` 传 agent 名）；旧 `/chat`、`/resume` 页面继续使用旧端点，不改交互。
- 事件回放/用量不做前端展示（仅 API），避免 P0 UI 膨胀。

### D11. 依赖与构建

- `agent-runtime/pyproject.toml` 新增 `pydantic>=2`、`litellm`、`fastmcp`；保持 `requires-python >=3.11`，若解析要求更高则只提升 agent 成员并同步调整 workspace（Docker 已是 3.14）。
- 用 `uv lock` 验证与 `openai==3.60.0`、`httpx2==2.16.2` 的兼容性；`scripts/requirements.sh` 重新导出三个 `requirements.txt`，Docker 必须 `--build`。
- 镜像体积/启动时间增加：健康检查 `start_period` 与 gunicorn `--timeout` 复核；必要时把 litellm 延迟导入（首次请求）。
- `fastmcp` 与Tool Bridge的官方 `mcp` SDK 可共存；agent 仅在 direct 模式使用。

### D12. 测试与兼容缝

- `create_app(llm_gateway=None, deepseek=None)`：`deepseek` 作为旧别名包装成 `FunctionGateway`，现有 fake 继续可用；新测试注入 `LLMGateway`。
- `resume_agent.run()` 保留原签名，内部调用 framework，`tests/test_agent_resume.py` 不改或只改 import。
- 新增测试：framework 单测（fake gateway/executor）、工具源、事件/运行存储、并发 409、取消、workspace 安全（`..`、绝对路径、符号链接、超时、输出上限、默认关闭）、编排深度、旧端点契约、端到端（Hub Server + Tool Bridge真跑）。
- 每个用例独立 PostgreSQL 库（沿用 conftest），迁移到 head。

## Risks / Trade-offs

- **自研框架的缺陷风险** → 分阶段 P0–P3，旧端点契约测试 + 兼容薄层；每阶段可独立回滚。
- **litellm / fastmcp 依赖冲突或镜像膨胀** → `LLMGateway` 双实现 + 延迟导入；先锁版本验证，冲突时切 OpenAI 兼容兜底。
- **Terminal 工具的 RCE/越权风险** → 默认关闭、workspace jail、命令环境白名单、资源限制、专门安全测试；容器沙箱列为后续 change。
- **事件表增长与查询变慢** → 索引 `(session_id, id)`、分页、保留天数、清理脚本；payload 只存必要字段。
- **多 worker 并发/取消** → 部分唯一索引保证单 run；取消轮询 DB；避免长事务。
- **编排递归/成本失控** → 深度 2、总调用上限、超限终止。
- **旧接口行为漂移** → chat/resume 兼容层、`suggested_actions` 由事件推导、219 用例回归。
- **提示词注入/破坏性工具** → 系统提示 + 工具 allow/deny + `destructive` 标记 + 服务端用户隔离。
- **前端新增入口的回归** → 新路由独立，旧页面不改；复用现有 composable。

## Migration Plan

1. P0：新增 framework 与注册表；chat/resume 通过兼容层转调；旧端点/测试全绿；general agent 上线（workspace/编排关闭）。Alembic 只加表。
2. P1：事件/运行存储、取消、usage、FileStore；旧 `messages` 继续写；回放接口上线。
3. P2：workspace 与内置工具，默认关闭；管理员通过 `AGENT_WORKSPACE_TOOLS_ENABLED` 开启；安全测试通过后放量。
4. P3：planner/executor 与 delegate/handoff，默认关闭；前端通用 agent 页上线。
- **回滚**：关掉对应环境开关、回退镜像；新增表为 additive，保留不删；不需要数据回滚。
- **数据**：无 SQLite/旧库迁移；`sessions/messages` 不动；`agent_events` 可按保留策略清理。

## Open Questions

- GLM 在 litellm 中走 `openai/` + `api_base` 还是原生 `zhipu/` 前缀，P0 用真实配置验证；映射表已支持覆盖，不影响 spec。
- 未来是否把 Terminal / FileEditor 迁移到每会话容器沙箱；属于独立 change，不阻塞当前范围。
