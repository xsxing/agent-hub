# LangGraph agent 运行时（Agent Runtime）

Agent Runtime 使用 LangGraph `StateGraph` 作为统一执行模型：agent 由
**系统提示词 + 工具集 + 模型配置**声明，图状态由 Postgres checkpointer 持久化；
运行时负责模型/工具节点、审批 interrupt/resume、checkpoint/回退、memory、
上下文压缩与编排。

## 1. 分层

```
agent-runtime/agent_runtime/
├── framework/
│   ├── models.py         pydantic: Event / ToolSpec / AgentSpec / AgentResult / ApprovalPolicy
│   ├── agent.py          LangGraph StateGraph：prepare_context -> model -> execute_tools
│   ├── llm_adapter.py    BaseChatModel 适配现有 LLMGateway
│   ├── tools.py          ToolSource 协议、静态/REST 工具源、绑定解析
│   ├── persistence.py    RunStore / EventStore / FileStore / 过期清理
│   ├── workspace.py      工作区（<user_id>/workspaces/<workspace_id>）+ sandbox 客户端
│   ├── orchestration.py  delegate / handoff / planner-executor 编排子图
│   └── presets/          chat / resume / general / planning
├── approvals/            ApprovalStore / 审批 API / 超时 sweeper / 令牌加密
├── checkpoints/          CheckpointStore / 回退 / LangGraph 状态复制 / 简历快照
├── context/              token 预算 / 工具结果清理 / 结构化摘要 / context API
├── memory/               LangGraph Store memory / 提炼 / 管理 API
├── graph_persistence.py  checkpointer/store 生命周期
├── setup_langgraph.py    部署迁移：初始化 LangGraph checkpointer/store 表
├── skills/               用户上传技能：包解析 / 存储 / 提示词 / load_skill 工具
├── knowledge/            知识库/RAG：jobs 任务 / 入库 / pgvector 检索 / search_knowledge / followups
├── steering.py           运行中补充要求存储（pending/applied/withdrawn/unapplied）
├── kb_worker.py          异步入库 worker（python -m agent_runtime.kb_worker）
├── agents.py             AGENTS 注册表
└── app.py                FastAPI 端点（统一 run 响应 + 新能力路由）
```

## 2. Agent 注册表与 preset

| name | 工具 | 说明 |
|---|---|---|
| `chat` | 无（绑定知识库/技能后追加 `search_knowledge` / `load_skill`；开启联网搜索后追加 `web_search` / `read_url`） | 日常聊天，多轮上下文；支持会话知识库、技能与联网搜索 |
| `resume` | `save_resume` / `list_resumes`（静态 schema）；绑定后追加知识库/技能工具；开启联网搜索后追加 `web_search` / `read_url` | 简历助手，返回 `suggested_actions`；支持会话知识库、技能与联网搜索 |
| `general` | Tool Bridge 动态发现的全部 MCP 工具，默认 deny `delete_resume`；支持会话技能与知识库 | 通用助手 |
| `planner` | 只读：`list_resumes` / `get_resume` | 产出计划 |
| `executor` | Tool Bridge工具，默认 deny `delete_resume` | 按计划执行 |
| `planning` | 只读工具 + `delegate` / `handoff` | 先规划再交给 executor |

新增 agent 只需在 `framework/presets/` 写一个 `AgentSpec` 并加入 `agents.py`，
不用复制循环代码。

## 3. 运行流程

### 3.0 工具调用（function calling）

术语约定：本文把模型返回 `tool_calls` 的过程称为**工具调用**（OpenAI 风格的 function calling），把运行时实际执行工具（本地工具源、Tool Bridge 或 sandbox）并回填结果称为**工具执行**。

模型只决定“调用哪个工具、传什么参数”，不直接执行任何函数。运行时把工具定义随模型请求一起发送；模型需要外部能力时返回一个或多个 `tool_calls`，运行时执行对应工具，并把结果作为工具消息（`role=tool`）回填，再次请求模型，直到模型不再调用工具或达到循环上限。正式契约见 [`openspec/specs/agent-llm-gateway/spec.md`](../openspec/specs/agent-llm-gateway/spec.md)。

工具定义（随模型请求发送）：

```json
{
  "type": "function",
  "function": {
    "name": "search_knowledge",
    "description": "在会话绑定的知识库中做语义检索。",
    "parameters": {
      "type": "object",
      "properties": {"query": {"type": "string"}},
      "required": ["query"]
    }
  }
}
```

模型返回（经网关归一化后的 `tool_calls`，`arguments` 已解析为对象，可一次多个）：

```json
{"id": "call_01", "name": "search_knowledge", "arguments": {"query": "退货政策"}}
```

运行时回填（工具消息）：

```json
{"role": "tool", "tool_call_id": "call_01", "name": "search_knowledge",
 "content": "1. 退货需在签收后 7 天内发起……"}
```

时序：

```
用户 → 运行时（系统提示词 + 工具定义 + 历史）→ 模型
                                      │
                          返回 tool_calls（可多个）
                                      ▼
                    运行时执行工具（本地工具源 / Tool Bridge / sandbox）
                                      │
                          工具结果回填为 role=tool 消息
                                      ▼
                                    模型 → … → 最终文本
```

业务失败不抛异常：运行时把可读错误作为工具结果回填，让模型自行纠正；未知工具或非法参数同样回填错误文本。

### 3.0.1 调用可靠性、用量账本与租户配额

- **可靠性**：生产路径用 `ResilientGateway` 包装 `LitellmGateway`：单次调用超时
  （`AGENT_LLM_TIMEOUT_SECONDS`，默认 60s）；可重试错误（429/5xx、网络、超时）
  指数退避 + 抖动重试（`AGENT_LLM_MAX_ATTEMPTS` 默认 3，`AGENT_LLM_BACKOFF_BASE_SECONDS`
  / `AGENT_LLM_BACKOFF_MAX_SECONDS`）；重试耗尽后按模型配置的 `fallback_models`
  依次切换同供应商备用模型（最多 3 个，`AGENT_LLM_FALLBACK_ENABLED` 控制）。
  不可重试错误（认证、参数、响应解析）直接抛出。流式调用只在尚未向前端输出任何
  事件前重试/fallback，已输出 token 后失败直接报错，避免重复输出。超时映射 HTTP
  504 `llm_timeout`。
- **用量账本**：每次运行结束（成功、失败、取消、配额终止、审批暂停）按实际响应
  模型把 `prompt_tokens` / `completion_tokens` / `cached_tokens` 写入
  `llm_usage`（同一 `run_id` 幂等覆盖，审批恢复后写入累计值）。只统计 token，
  不估算费用。
- **租户配额**：`usage_quotas` 支持全局默认（`user_id IS NULL`）与按用户覆盖，
  `period` 为 `daily`/`monthly`（UTC 自然边界），限制 token 用量。
  运行前预检超限返回 429 `quota_exceeded`；运行中由 `ctx.extra["quota_guard"]`
  在每次模型调用前检查，超限返回 `stop_reason="quota_exceeded"` 并终止。并发运行
  允许少量软超限。默认不限配额（`AGENT_QUOTA_ENFORCEMENT_ENABLED=true` 但无配额行
  时不拦截）。
- **管理入口**：`/settings` 模型配置区可多选备用模型；页面提供「用量与配额」面板
  （全局默认/用户覆盖与近 30 天 token 用量，仅统计 token，不展示金额或成本）。

### 3.0.2 可观测性（Tracing / Metrics）与用量看板

- **配置**：
  - `AGENT_OTEL_ENABLED`（默认 `false`）：是否启用 OpenTelemetry tracing；关闭时
    `span()`、请求头注入全部为 no-op，不初始化 exporter。
  - `AGENT_OTEL_SERVICE_NAME`（默认 `agent-runtime`）：resource `service.name`。
  - `AGENT_OTEL_EXPORTER_OTLP_ENDPOINT`（默认空）：OTLP/HTTP collector 基地址
    （如 `http://otel-collector:4318`，自动补齐 `/v1/traces`）；启用但留空时使用
    `http://localhost:4318`。非法 URL 在 `Settings.from_env()` 阶段 fail fast。
  - `AGENT_METRICS_ENABLED`（默认 `true`）：是否记录指标并暴露 `/metrics`；
    设为 `false` 时端点返回 404，运行期不写入指标。
- **Span 结构**：`agent.run`（`agent` / `agent.name`、`run_id`、`session_id`、
  `model`、`user_id`、结束时 `stop_reason` / `llm_calls` / `tokens` / `llm_retries` /
  `llm_fallbacks`）、`llm.call`（`provider`、`model`、`stream`、`attempts`、
  `fallback_index`、`prompt_tokens`、`completion_tokens`、`duration_ms`）、
  `tool.execute`（`tool`、`approval_required`、`blocked`、`ok`、`duration_ms`）、
  `approval.wait`（审批决策等待毫秒 `wait_ms`）与 `sandbox.request`
  （`method`、`path`、`status_code`）。出站 Tool Bridge / sandbox HTTP 请求会注入
  W3C `traceparent`。**span 属性不包含消息正文、工具参数、API Key 或用户令牌**；
  异常会 `record_exception` 并标记 `ERROR` 状态。`ResilientGateway` 的
  `attempts` / `fallback_index` 写入响应元数据并累计到运行指标
  `llm_retries` / `llm_fallbacks` 与 `model_usage[model]` 的 `retries` / `fallbacks`。
- **Prometheus 指标**：`GET /metrics` 返回标准文本格式（`text/plain; version=0.0.4`），
  **无鉴权，仅供 agent-runtime 内部端口抓取；gateway 显式返回 404，不要对外暴露**。
  指标包括 `agent_runs_total{agent,stop_reason}`、`agent_run_duration_seconds{agent}`、
  `llm_calls_total{provider,model,outcome}`、`llm_call_duration_seconds{provider,model}`、
  `llm_retries_total{provider,model}`、`llm_fallbacks_total{provider,model}`、
  `tool_calls_total{tool,ok}`、`tool_call_duration_seconds{tool}`、
  `approvals_total{decision}`（`approve` / `reject` / `cancel`）、
  `tokens_total{provider,model,kind}`（`prompt` / `completion` / `cached`）、
  `output_safety_total{agent,action,category}`（输出拦截/脱敏/告警，按命中类别计数）与
  `citation_checks_total{agent,required,ok}`（引用校验结果）。
- **管理 API**（管理员，复用 `get_admin_user`；时间参数 ISO 8601，默认近 30 天 UTC，
  非法或 `to <= from` 返回 400）：
  - `GET /api/admin/observability/overview?from=&to=`：运行状态计数、错误率、
    平均/P95 延迟、token 总量、工具失败率、审批通过/拒绝/取消、重试与
    fallback 计数。运行指标按 `agent_runs.started_at` 过滤；token 优先取区间内
    `llm_usage`；工具来自 `agent_events.kind='tool_result'`；审批来自
    `agent_approvals.decided_at`（`expired` 归入 rejected）。
  - `GET /api/admin/observability/tools?from=&to=`：按工具返回调用/失败次数、失败率
    与平均耗时（事件 payload 带 `duration_ms` 时统计，否则为 null）。
  - `GET /api/admin/usage/timeseries?from=&to=&interval=day&group_by=model|agent|user`：
    按 UTC 日期分桶的输入/输出 token 与调用次数；`calls` 为 `llm_usage` 行数
    （当前一次运行同一模型合并为一行，作为调用次数近似）。
- **Web Console**：管理员菜单新增「观测与用量」页 `/observability`（`meta.admin` +
  后端 403 双重限制）：指标卡、近 7/30 天切换、纯 SVG 每日 Token 趋势图
  （含悬停/键盘 tooltip 与数据表视图）、模型/Agent 用量表、工具失败率表与运行状态分布。
- **数据保留**：看板与 tracing 不新增外部基础设施；数据沿用现有表与保留清理策略。

### 3.1 一次 agent 请求

```
POST /api/agents/<name>/chat
        │
        ▼
[1] 鉴权：Authorization: Bearer -> server GET /api/auth/me
        │
        ▼
[2] 校验 body / agent 是否存在 / session 是否属于当前用户
        │
        ▼
[3] RunStore.start(session_id)
        ├── 已有 running ──▶ 409 session_busy
        └── 超过 15 分钟的遗留 running 自动置为 error
        │
        ▼
[4] 追加本次 user 消息；thread_id = sessions.langgraph_thread_id
        │
        ▼
[5] LangGraph StateGraph：
        prepare_context（memory 注入 + 上下文压缩）
          -> model（带 tools 调 LLM，可能返回 tool_calls）
          -> execute_tools（执行模型请求的工具并回填；写/破坏性工具先 interrupt）
               ├── 需要审批 -> 返回 status=requires_approval
               └── 不需要 -> 工具执行 -> 回到 model
        │
        ▼
[6] 每条事件写 agent_events；RunStore.finish(status, metrics)
        │
        ▼
[7] messages 追加 assistant；resume 追加 suggested_actions
        │
        ▼
[8] 自动创建 checkpoint（消息/事件游标 + 简历/资源/摘要快照）
        │
        ▼
{run_id, session_id, status:"completed", reply, suggested_actions?}
{run_id, session_id, status:"requires_approval", approval}
```

审批决策端点用 `Command(resume=...)` 恢复同一 thread，返回同一结构；超时按拒绝恢复图。

模型如何返回 `tool_calls`、运行时如何回填，见 §3.0。

- 业务工具的执行统一经 Tool Bridge `POST /api/tools/<name>/call`；工作区工具经 sandbox 执行。
- 业务失败用 `Observation(ok=False)` 回填，不抛异常；传输/认证失败向上抛，
  应用层映射 502/401。
- 取消：`POST /api/agents/<name>/chat/<sid>/cancel` 写
  `agent_runs.cancel_requested`；运行循环在每个模型/工具步骤前查库。

### 3.2 工具执行链路

本节描述模型请求之后、运行时如何到达后端的传输链路；模型侧如何发起调用与回填见 §3.0。

```
general agent（默认工具源）：
  RestMcpProxySource
    ├── GET  /api/tools               ──▶ client ──▶ server /mcp（发现 schema）
    └── POST /api/tools/<name>/call   ──▶ client ──▶ server /mcp（执行）

resume agent：
  StaticToolSource
    └── save_resume / list_resumes ──▶ client REST ──▶ Tool Bridge ──▶ server /mcp

workspace 工具（默认关闭）：
  WorkspaceToolSource（sandbox facade）
    └── POST http://sandbox:8000/v1/tools/<tool>（X-Sandbox-Token）
         └── sandbox 服务在工作区容器内执行 terminal / file_editor / glob / grep
              （--network none、只读根、非 root、仅挂当前工作区目录）
        只在 AGENT_WORKSPACE_TOOLS_ENABLED=true 且 preset 的 workspace_tools 启用时出现
```

Hub Server 的 `/mcp` 是标准 MCP 服务端（`hub_server.asgi:app`，uvicorn）：同时提供
Streamable HTTP（`/mcp`）与 SSE（`/sse` + `/messages/`），除 tools 外还有 resources
（`agent-hub://health`、`agent-hub://users/me`、`agent-hub://orders/{id}`、
`agent-hub://resumes/{id}`）、prompts（`summarize-orders`、`improve-resume`）与
`progressToken` 进度通知。gateway 把 `/mcp`、`/sse`、`/messages/` 转给 Hub Server
（关闭缓冲、长读超时）。

Tool Bridge 的 `McpClient` 异步方法（`alist_tools` / `acall_tool`）默认在进程内复用 MCP 会话：
按 `(MCP URL, sha256(token))` 缓存已初始化的 `ClientSession`，每 token 默认一个、串行执行，
空闲 TTL 或认证/网络/协议错误后关闭并在下次调用重建，不自动重试。等待可用会话超过
`MCP_POOL_ACQUIRE_TIMEOUT`（默认 10 秒）时返回 503 `mcp_pool_busy`；Tool Bridge 的
`/health` 返回当前 worker 的池计数快照（`entries` / `created` / `hits` 等）。会话池原生
async，不再需要后台事件循环线程。每个 uvicorn worker 独立一个池，总连接数约为
`workers × MCP_POOL_MAX_SESSIONS`。

`TOOL_BRIDGE_WORKERS`、`MCP_POOL_MAX_SESSIONS`、`MCP_POOL_IDLE_SECONDS`、
`MCP_POOL_MAX_PER_TOKEN`、`MCP_POOL_ACQUIRE_TIMEOUT` 的默认值与说明见 [`operations.md`](operations.md#环境变量)。token 只以 SHA-256 哈希作为池键，不写入日志。

### 3.3 编排流程

```
planning 入口
      │
      ▼
  planner（只读工具）
      │ delegate(agent=executor, task=...)
      ▼
  executor（可写工具，默认 deny delete_resume）
      │
      └── 同一 session / 同一 workspace
          events.agent = planner / executor
          events.parent_run_id = 父 run
  限制：深度 2、总模型调用 32、handoff 3

  handoff：当前 agent 结束后把控制权交给目标 agent，
          事件流出现 handoff 事件，最终回复来自目标 agent。
```

### 3.4 数据模型

```
workspaces 1 ─── N sessions       （每用户一个不可删除的默认工作区）
    │
    ├── 1 ─── N workspace_members （共享成员 editor/viewer；owner 由 workspaces.user_id 隐式表示）
    │
    └── 磁盘目录 <workspace_root>/<owner_user_id>/workspaces/<workspace_id>

sessions 1 ─── N messages          （旧历史接口只读这张表）
    │
    ├── 1 ─── N agent_runs          （运行生命周期 / 取消 / 用量）
    │              │
    │              ├── 1 ─── N agent_events   （完整事件流，id 递增）
    │              └── 1 ─── N agent_stearings（运行中补充要求）
    │
    ├── 1 ─── N agent_files         （DB 版 FileStore，按会话隔离）
    │
    ├── 1 ─── N kb_answer_watches   （用户对未答问题的关注与依据）
    │
    ├── N ─── N skills              （session_skills：会话级技能绑定）
    │
    └── N ─── N knowledge_bases     （session_knowledge_bases：会话级知识库绑定）

api_keys / audit_logs               （服务 API Key 哈希与治理审计，按用户/服务库隔离）
```

`sessions.workspace_id` 是 NOT NULL 外键；同一工作区的会话共享工作区文件与 sandbox 容器。
共享工作区按工作区角色授权：viewer 只读、editor 可写、owner 可管理成员/重命名/删除；工作区文件目录仍按
所有者 `owner_user_id` 布局。`agent_files` 仍是数据库版 FileStore（按会话），与磁盘上的工作区文件是两套存储。
API Key 只存 SHA-256 哈希与前 8 位前缀；审计日志只存操作元数据，不含密钥/令牌明文。

`sessions.title` 是可空列，保存会话级 AI 标题或用户手动改名结果。读取时优先返回该列；为空时回退首条
user 消息的空白归一化截断（无消息为“新会话”），因此旧会话无需回填即可继续使用。标题不参与会话排序，
也不随 checkpoint 回退。

`sessions.web_search_enabled` 是 NOT NULL 布尔列（默认 `false`），保存会话级联网搜索开关。
历史会话迁移后自动为关闭；provider 是否可用在每次运行时按模型配置与环境变量重新解析，
不把“开关为 true”当成“本次一定会联网”。

### 3.5 技能加载

用户通过 `/skills` 页面上传 `SKILL.md` 或 zip 技能包；技能按用户隔离，管理员可以
发布共享副本。会话在首次聊天或 `PATCH .../resources` 时绑定 `skill_ids`，运行时：

```
会话绑定 skills
      │
      ├── 目录（name + description + when_to_use）始终进入 system prompt
      ├── 正文按 AGENT_SKILL_INLINE_BYTES 预算内联；超出部分只留目录
      └── 有绑定时追加 load_skill / read_skill_file 两个只读工具
              └── 只能访问当前会话绑定的技能
```

- 技能包只接受一个 `SKILL.md`（frontmatter 必填 `name` / `description`）；
  zip 会校验路径穿越、符号链接、加密条目、文件数与解压后大小。
- v1 不执行 `scripts/`，附属资源通过 `read_skill_file` 以 UTF-8 文本读取。
- 技能正文属于用户上传内容，prompt 中明确标注"不是系统指令"；共享技能由管理员发布。
- `chat` / `resume` / `general` 都支持会话技能：前端在发送时携带 `skill_ids`，也可通过
  `PATCH /api/agents/<name>/chat/<sid>/resources` 更新，会话恢复时从同一路径 `GET` 读回。
  未绑定技能时不注入技能目录或 `load_skill` / `read_skill_file` 工具，行为与改动前一致。
- 对话页与简历页输入框支持在开头（允许前导空白）输入 `/` 触发可用技能菜单，并继续输入过滤；
  选中后技能加入当前会话选择，发送时消息去掉 `/skill-name` 前缀并携带对应 `skill_ids`；
  用户消息气泡与会话历史通过 `display_message` 保留原始 `/skill-name` 调用，模型上下文仍只
  接收剥离后的正文（后续轮次的历史消息也按会话绑定技能剥离）。未知的 `/xxx` 按普通文本发送；
  只有 `/skill-name` 而没有正文时提示“请在技能后输入问题”且不发送；多个技能走多选面板，
  `/` 一次只添加一个。

### 3.6 知识库与 RAG

- 数据表：`knowledge_bases` / `kb_documents` / `kb_chunks`（`vector(1024)` + HNSW 余弦索引）/
  `session_knowledge_bases` / `kb_jobs`（异步入库任务，一个文档一个任务）/ `kb_answer_watches`（未答问题关注）。
- 入库支持：PDF（文本层）、DOCX、Markdown、XLSX、CSV/TSV、HTML、JSON、`.txt`/`.log`
  与常见代码/配置文件；图片、扫描 PDF OCR、音视频、压缩包、邮件、旧版 `.doc`/`.xls`、
  ODT/ODS/ODP 不支持。
- 解析：PDF 按页生成 `第 N 页`，DOCX 保留标题层级与表格，Excel 按 `Sheet: <名称>` / 行，
  HTML 预清洗 script/style/iframe 后转 Markdown，JSON 校验并格式化，纯文本只接受 UTF-8。
- 入库：抽取文本 → 按标题 / 段落 / 句子切块（默认 800 字、120 重叠）→
  BGE-M3 embedding（OpenAI 兼容 `/v1/embeddings`）→ 写 `kb_chunks`。
- 异步任务：上传 `POST /api/knowledge/bases/<id>/documents/jobs` 创建 `queued` 文档 + `kb_jobs`；
  独立 `kb-worker` 用 `FOR UPDATE SKIP LOCKED` 领取，状态 `queued → running → ready/failed/cancelled`，
  写进度、attempts、error；重试复用同一任务行，取消 running 任务置 `cancel_requested` 并在下一批前清理切块。
  单次最多 10 个文件/总 20MB（可配）；同一知识库内 checksum 去重。同步单文件端点保留兼容。
- 限制：单文档 20MB / 5000 切块；PDF 500 页；Excel 50 sheet、每 sheet 2000 行/50 列；
  DOCX 20000 块；nginx 请求体 25m、代理读写超时 300s。
- 错误码：`unsupported_file_type`、`legacy_format`、`no_text`、`parse_failed`、`chunk_limit`、
  `payload_too_large`；失败文档保留 `failed` 状态与可读原因，不留部分切块。
- 检索：会话绑定 `kb_ids` → system prompt 增加知识库目录 → `search_knowledge(query, top_k?, kb_id?)`
  使用混合召回：jieba 分词（`heading_path` + 正文）构建 PostgreSQL 全文腿，pgvector 余弦构建
  向量腿，两腿各取 `candidate_limit`（默认 `AGENT_KB_HYBRID_CANDIDATES`=20，请求可覆盖为 1-100，
  小于 `top_k` 时按 `top_k`）后按 RRF（`AGENT_KB_RRF_K`，默认 60）融合去重；融合后按每文档/
  每标题软配额（默认 3/2）与内容 hash 去重，再按需送自托管 TEI/Infinity 交叉编码器重排。返回
  `[n] 《文件名》§标题（片段，相关度）`，并把结构化片段写入 `ToolResultEvent.meta.chunks`，
  `meta.retrieval` 携带 `mode` / `rerank` / `score_kind` / `exhaustive` / `candidates`。
  `citations.py` 把 `meta.chunks` 归一化为 `[{index, filename, heading_path, seq, content, score}]`
  （清理危险控制字符、复用 `redact_secrets`、正文最多 1200 字符），按事件时间归属到对应的
  assistant 消息：消息历史、checkpoint 公开视图、导出与公开分享都复用同一份最小引用元数据。
  `AGENT_RERANK_PROVIDER` 选择 `tei`（默认）或 `infinity`，同一模型下排序效果一致；
  可选 `AGENT_RERANK_BASE_URL` 为空时跳过重排（`rerank=disabled`）；重排不可达/超时降级为
  融合结果（`rerank=unavailable`）；`AGENT_KB_EXHAUSTIVE_RERANK_MAX_CHUNKS` >0 且重排可用时，
  `ready` 切块总数不超过阈值的知识库走全量重排（`exhaustive=true`）。
- 会话能力：`chat` / `resume` 与 `general` 都开启知识库。发送时携带 `kb_ids`，或通过
  `PATCH /api/agents/<name>/chat/<sid>/resources` 更新，会话恢复时从 `GET` 同一路径读回；
  未绑定知识库时不注入知识库目录或 `search_knowledge`，行为与改动前一致。
  `search_knowledge` 只能检索当前会话绑定的知识库，模型参数不能扩大范围。
- **未答问题关注（answer watches）**：`kb_answer_watches` 表记录用户对某条 assistant 回答的完整问题与已绑定知识库（`pending` / `notified` / `cancelled`）。`process_document` 在文档置 `ready` 并提交切块后触发 `check_watches_for_document`：只检索该文档片段（`retrieval.search(..., document_id=doc.id)`），由模型严格判断原文是否明确回答问题，命中后写入 `evidence`（文档、章节、原文摘录）并置 `notified`；`checked_document_ids` 保证重复处理不重复提醒。判定失败只记日志，不影响入库 `ready`；第一版提醒随会话关注列表返回并在原回答旁展示依据卡片。
- 直接检索：`POST /api/knowledge/search` 接收 `{kb_ids, query, top_k?, candidate_limit?}`（`kb_ids`
  为非空字符串数组并去重，`query` 非空，`top_k` 1-10 默认 `AGENT_KB_SEARCH_TOP_K`，
  `candidate_limit` 1-100 默认 `AGENT_KB_HYBRID_CANDIDATES`，小于 `top_k` 时按 `top_k`），
  与 `search_knowledge` 复用同一混合检索管线，返回 `{chunks, retrieval}`；每个片段含 `chunk_id`、
  `kb_id`、`document_id`、`filename`、`seq`、`heading_path`、`content`、`score`（最终排序分 0-1），
  以及可空的阶段分 `vector_score` / `lexical_score` / `rerank_score`，按 `score` 降序；无命中
  返回 200 + 空数组。`retrieval.score_kind` 说明 `score` 是重排分（`rerank`）、固定分母归一化
  RRF 排序分（`rrf`，单腿 rank-1 不超过 0.5）还是余弦相似度（`cosine`）。
- 权限：私有库仅 owner 可读写；共享库由管理员创建/发布，所有登录用户可读、可绑定。
  直接检索按 `can_read` 校验（管理员可检索任意用户的私有库）；聊天/简历会话绑定按
  `can_bind` 校验（只能绑定自己的或已发布的共享库），跨用户私有库返回 400
  `knowledge_not_available`，不泄漏库是否存在。
- **embedding 是可选依赖，重排是可选增强**：平台启动不连接、不探测、不阻塞；embedding 未配置/
  不可达时同步接口与直接检索返回 503（`embedding_not_configured` / `embedding_unavailable`），
  异步任务置 failed 并记录原因；重排未配置时跳过、不可达/超时时降级为融合结果并继续返回 200
  （`retrieval.rerank=unavailable`）。会话内 `search_knowledge` 只在 embedding 不可用时返回
  可读错误，普通对话与简历工具照常继续。
- 任务中心：`/knowledge/tasks` 支持状态/知识库/文件名筛选、limit/offset 分页、进度/错误/尝试次数、
  3s 轮询（页面隐藏暂停）、单条/批量重试/取消和跳转知识库。
- 数据库镜像使用 `pgvector/pgvector:pg17`；可选 embedding 服务见 `deploy/docker-compose.embedding.yml`。

### 3.7 联网搜索（web_search / read_url）

联网搜索是 `chat` 与 `resume` 的会话级能力，默认关闭；开启后由运行时追加两个只读工具。
搜索 provider 与对话模型解耦，按以下顺序选择（`AGENT_WEB_SEARCH_PROVIDER`，默认 `auto`）：

1. `auto`：对话模型是 DeepSeek（`provider=deepseek`，或 `custom` 且 base URL 为
   `https://api.deepseek.com`）且有 DeepSeek Key → **DeepSeek Search/Fetch**；
2. 否则配置了 Tavily Key → **Tavily Search/Extract**；
3. 都没有 → 不显示入口、不注入工具。

`AGENT_WEB_SEARCH_PROVIDER=deepseek|tavily` 可强制指定；`AGENT_WEB_SEARCH_ENABLED=false`
关闭全部联网搜索。DeepSeek Key 解析顺序：`AGENT_WEB_SEARCH_DEEPSEEK_API_KEY` →
当前 DeepSeek 模型 Key（仅 DeepSeek 对话）→ `DEEPSEEK_API_KEY`；Tavily 只使用
`AGENT_WEB_SEARCH_TAVILY_API_KEY` / `TAVILY_API_KEY`，不会复用对话模型 Key。

会话级覆盖：`sessions.web_search_provider`（`deepseek` / `tavily` / `null`）。`null` 跟随全局
默认；页面在有两个可用 provider 时显示「搜索源」选择器。`GET /api/agents` 的
`capabilities.web_search_providers` 与 `web_search_default_provider` 提供可选项与「自动」的
实际含义。DeepSeek 模型默认仍用 DeepSeek，但可以在单个会话里切到 Tavily。

工具：

- `web_search(query, count?)`：调用当前 provider 的搜索接口，返回带编号的标题、URL、摘要，
  以及提供方返回的日期/站点/相关度/权威度。`count` 限制在 1–10。
- `read_url(url)`：只接受 http/https、无用户名密码、≤8192 字符的 URL；返回截断后的
  Markdown 正文，超出 `AGENT_WEB_FETCH_MAX_CHARS` 时注明已截断。

DeepSeek 对应 `POST /v1/tools/search` 与 `/v1/tools/fetch`；Tavily 对应
`POST /search`（`search_depth=basic`、不取 `raw_content`）与 `/extract`
（`extract_depth=basic`、`format=markdown`）。Tavily 不返回标题时，从正文首个
Markdown 标题提取，取不到用 URL。

会话开关：

- `POST /api/agents/{chat|resume}/chat` 可带 `web_search: true|false`；新会话据此初始化，
  已有会话显式提供则更新。
- `GET/PATCH /api/agents/<name>/chat/<sid>/resources` 返回/接受 `web_search` 与
  `web_search_provider`；只提交其中任意一个也合法。`web_search_provider` 传 `null`
  表示清除覆盖、回到自动。
- `GET /api/agents` 的 `capabilities.web_search` 表示“agent 支持且当前 provider 可用”；
  `general` / `planning` 等其他 agent 不支持，PATCH 返回 400 `web_search_not_supported`。

安全与降级：搜索/抓取失败只返回可读工具错误，会话继续；事件与 `Observation.meta`
不落 API Key、Authorization 头、摘要全文或网页正文。未开启或 provider 不可用时运行
不发起任何搜索/抓取请求。费用方面，DeepSeek 约 $0.75/千次成功请求，Tavily 每月
1000 免费 credits、之后约 $0.008/credit；会话默认关闭以控制成本。

### 3.8 模型网关流式契约

`LLMGateway` 在同步 `chat` 之外提供 `stream_chat(messages, tools, config)`，返回
`AsyncIterator[LLMStreamEvent]`；非流式路径行为不变。

- **事件形状**：`LLMStreamEvent(text=..., response=None)` 表示一段文本增量，按到达顺序产出；
  最后一个事件为 `LLMStreamEvent(response=LLMResponse(...))`，携带聚合后的完整正文、
  `tool_calls`、`usage` 与 `latency_ms`。`tool_calls` 分片只在网关内部按 `index`
  聚合，不产生文本事件；结束时若参数拼接不是合法 JSON 对象，按 API 错误处理。
- **供应商回退**：DeepSeek 走 `deepseek/<model>`，GLM / 自定义供应商走
  `openai/<model>` + `api_base`，与同步调用的映射一致。流式请求优先带
  `stream_options={"include_usage": True}`；供应商在产出任何 chunk 前以 API 类错误
  拒绝该选项时，去掉它重试一次。供应商未提供 usage 时仍记录耗时。
- **错误分类**：沿用 auth / network / api 三类。鉴权与网络错误直接抛出，不做
  `stream_options` 回退；已开始输出后的错误同样按分类抛出，由应用层转成流内
  `error` 事件。错误文本统一经 `_safe_error_text` 去掉 API Key。
- **LangChain 适配**：`LLMGatewayChatModel` 实现 `_astream`，文本增量产出
  `AIMessageChunk`，结束 chunk 正文为空并携带 `tool_calls` / `usage_metadata` /
  `response_metadata`；`astream` 累加结果与 `ainvoke` 等价。

### 3.9 模型侧缓存

- **稳定前缀**：工具定义与静态 system prompt 组成缓存前缀，按供应商渲染顺序位于
  messages 之前；同一会话内保持字节稳定。memory、结构化摘要、历史消息按固定层序
  后置；时间戳、运行/会话标识、随机排序不得进入稳定前缀。
- **逻辑分层而非强制拆消息**：memory 与摘要位于静态前缀之后、历史之前；实现可以
  内联在 system 消息中，也可以拆成独立 system 消息。只接受单条 system 消息的
  供应商在序列化时按层序合并。
- **确定性**：工具按名称排序；相同工具集合产生相同 OpenAI 定义。工具集合、模型或
  供应商变化视为缓存重置。
- **供应商能力**：DeepSeek 与已确认的 OpenAI 兼容模型为自动前缀缓存，不发送缓存
  参数；GLM / 自定义默认 `unknown`，只记录其实际上报的字段。Anthropic 等需显式
  创建缓存的供应商本次不启用。
- **用量与诊断**：`GET .../usage` 返回缓存命中/未命中/写入 token、命中率与重置原因计数，
  不含任何计费数据。流式运行期间每次模型调用后还会通过 `usage` SSE 事件推送最新用量；该
  事件仅用于传输，不写入事件记录。运行开始时计算一次稳定前缀摘要，
  与上一次终态运行比较，识别 `memory_changed` / `prefix_changed` / `model_changed` /
  `provider_changed`；压缩记录 `compression`。
- **前端展示**：`/agents/chat` 与 `/resume` 的「用量」面板展示同一份会话聚合；默认摘要
  显示输入/输出 token 与缓存命中率，展开后显示缓存 token、耗时、调用次数、运行数与重置
  原因。面板无需刷新入口，随会话加载、运行完成、审批决策、checkpoint 恢复及流式模型调用
  自动更新。供应商未上报缓存时显示「未上报」，不伪造 0%。

### 3.10 思考过程展示

推理模型（如 `deepseek-reasoner`）通过独立的 `reasoning` 字段返回思考内容；运行时把它与正文
严格分离，随流式事件下发，并在运行结束时持久化到消息历史。

- **前端展示**：`/agents/chat` 与 `/resume` 的助手气泡在正文上方渲染可折叠的「思考过程」
  （`web-console/src/components/ThinkingBlock.vue`）。流式且正文未开始时默认展开，随
  `reasoning` 事件增量更新；正文出现或运行结束后自动收起，用户手动展开/收起后不再被自动
  状态覆盖。思考内容与正文一样经 `MarkdownView`（marked + DOMPurify）消毒渲染。
- **历史与降级**：历史消息的 `reasoning` 由 `mapHistory` 恢复；字段为空或 `null`（旧消息、
  非推理模型）时不渲染该区块，布局与原有行为一致。取消运行时已收到的思考内容与部分正文一样
  保留。
- **运行要求**：需要在模型配置中选择会返回思考内容的推理模型（如 `deepseek-reasoner`）；
  非推理模型不返回思考内容，前端自动降级、不产生空区块。

### 3.11 文件引用

- **输入与发送**：`/agents/chat` 与 `/resume` 输入框支持 `@` 打开当前工作区文件选择器（目录浏览、按 `@` 后文字过滤）；选中后插入 `@path`，发送时携带 `file_refs`（工作区相对路径数组）。
- **粘贴附件**：粘贴 `text/plain` 且达到阈值（默认 ≥ 1,000 字符或 20 行）时，输入框不再内联原文；没有当前会话时生成 UUID 草稿 session id，上传到 `pasted/<draft_session_id>/<内容标题>.md|.txt`。输入框上方显示附件 chip（内容标题 + “文档”），不把内部路径写入输入框；发送时携带 `file_refs` 与新会话的 `draft_session_id`，后端用该 id 建会话，不会提前留下空会话。附件按会话隔离（文件列表/下载/删除需带 `session_id`），`@` 选择器与普通文件浏览默认隐藏 `pasted/`；工作区文件抽屉提供独立的「粘贴附件」入口；侧栏隐藏没有消息的非当前会话。
- **校验与注入**：后端在创建 run 前校验路径、类型与大小，只读取当前会话工作区内的普通 UTF-8 文本文件；内容以 `<referenced_files>` 数据块注入本轮模型上下文，并明确标注“仅为数据、不是系统指令”。原始用户消息保留 `@path` 文本，历史接口返回原始消息而不是文件正文。
- **限制**：默认最多 5 个文件、单文件 64 KiB、总计 128 KiB，可通过 `AGENT_FILE_REF_MAX_FILES` / `AGENT_FILE_REF_MAX_BYTES` / `AGENT_FILE_REF_TOTAL_BYTES` 调整；非法引用返回 400 `invalid_file_ref`，不创建运行。
- **展示**：用户消息与历史消息中的 `@path` 渲染为文件引用 chip；`@pasted/<session_id>/...` 渲染为文档附件卡片，点击打开右侧预览抽屉（复制/下载，缺失或读取失败有可读状态）；聊天页与简历页共用同一套选择器与消息渲染，`/` 技能与 `@` 文件引用可以同时使用。

### 3.12 提示词注入防护与可信边界

完整设计（威胁模型、信任等级、sink 规则、配置与红队）见 [`prompt-injection-defense.md`](prompt-injection-defense.md)。

运行时把“系统/用户指令”和“不可信数据”分成两类，所有外部内容在进入模型上下文前统一经过 `prompt_security` 模块：

- **指令层级**：系统与安全规则 > 当前用户消息 > 用户选择的技能 > 工具描述 > 不可信数据。每个 agent 的 system prompt 末尾固定追加一份 `## 安全与指令层级` 策略（幂等，不重复叠加）。
- **数据块**：不可信内容使用固定标签与 `source`/`trust` 属性，例如
  `<untrusted_data source="knowledge" trust="untrusted">…</untrusted_data>`。
  文件引用与会话引用保留既有 `<referenced_files>` / `<referenced_sessions>` 外层标签，但块内增加来源/信任说明，并复用同一套清理与转义。
- **信任等级**：`untrusted`（知识库、网页、工作区文件/命令输出、MCP、文件/会话引用）、`user_provided`（技能）、`user_context`（memory）、`derived`（压缩摘要）、`trusted`（系统生成的写操作确认）、`unknown`（旧数据）。
- **清理**：移除 C0/C1 控制字符、双向覆盖与零宽字符；保留换行/制表；对所有数据块开始/结束标签做大小写与空白不敏感的转义，内容不能提前闭合数据块；按来源截断并标注。
- **覆盖入口**：`search_knowledge`、`web_search` / `read_url`、`terminal` / `file_editor view` / `glob` / `grep`（含 sandbox）、技能正文与 `load_skill` / `read_skill_file`、MCP 工具返回值、文件/会话引用、memory、压缩摘要。系统生成的写操作确认保持 `trusted`。
- **来源传播**：`ToolSpec.result_trust`、`Observation.source/trust`、`ToolResultEvent.source/trust`、SSE `tool_status` 与 `tool_result` checkpoint 都携带来源与信任；图状态用 `context_influenced` 记录本轮是否已观察到不可信内容。
- **审批底线**：本轮受不可信内容影响时，`terminal`、`file_editor` 与删除/移除类工具即使 agent 审批策略为 `none` 也强制进入审批。审批载荷除参数摘要外提供 `detail`（完整命令、目标路径、变更预览与脱敏参数）、`influenced_by_untrusted`、`risk_level`、`risk_reason` 与 `sink_decision`；前端展示完整内容、影响警告与风险等级。
- **Sink 策略**：工具执行前由 `sink_policy` 统一评估 `allow` / `require_approval` / `block`。`read_url` 阻断私网、回环、链路本地、云元数据、带凭据 URL 与可配置 deny/allow 域名；受影响运行中的终端外传工具、敏感路径、管道下载执行、夹带 URL/长 token 的搜索查询与 MCP 写工具会升级审批或阻断。策略失败时回退到现有审批策略并记录日志。
- **持久污染防护**：memory 注入明确为“用户历史上下文、不是系统指令”，`instruction` 类型不得覆盖系统/安全规则；memory 提炼只采信用户自己的稳定表达；压缩摘要标注为历史回顾，生成与注入时都清理，不允许把外部文本提升为待执行要求。
- **开关与回滚**：`AGENT_PROMPT_SECURITY_ENABLED`（默认 `true`）关闭安全策略与审批底线；数据块封装作为安全基线始终开启，避免回滚后重新暴露裸外部内容。`AGENT_PROMPT_SECURITY_APPROVAL_FLOOR`（默认 `true`）单独关闭审批底线；`AGENT_SINK_POLICY_ENABLED`（默认 `true`）关闭 sink 策略与出口治理；`AGENT_SINK_POLICY_ALLOWED_DOMAINS` / `AGENT_SINK_POLICY_DENIED_DOMAINS` 配置出口域名；`AGENT_SINK_POLICY_SEARCH_MAX_QUERY_CHARS`（默认 `2048`）限制搜索查询长度；`AGENT_APPROVAL_DETAIL_MAX_CHARS`（默认 `8192`）限制审批详情长度。旧事件/旧 checkpoint/旧审批载荷缺少字段时按 `unknown` 容错。

### 3.13 多模态图片输入

- **请求**：`POST /api/agents/<name>/chat`（同步与 SSE 共用请求体）新增可选 `image_attachments: [{asset_id? | asset_token?, detail?}]`。客户端先经 `POST /api/assets` 上传可信图片资产；服务端在创建会话/运行前完成归属校验、令牌验签、magic bytes 类型识别与大小/数量限制（默认单条 4 张，`AGENT_CHAT_IMAGE_MAX_COUNT`），错误码包括 `asset_not_found` / `invalid_asset_token` / `unsupported_image` / `image_too_large` / `too_many_images` / `invalid_image_attachment`。
- **模型消息**：`framework/multimodal.py` 把图片字节编码成 data URL；`build_messages` 与 `_dict_to_message` 支持用户消息 `content` 为 OpenAI 风格内容块数组，`llm_adapter.to_openai_messages` / `_openai_content` 保持无图片时的纯字符串形状，有图片时输出 `[{"type":"text","text":...},{"type":"image_url","image_url":{"url":"data:...;base64,...","detail":"auto|low|high"}}]`。网关（`LitellmGateway` / `OpenAICompatibleGateway`）原样透传多模态 messages，流式与非流式行为一致。
- **历史与持久化**：`messages.image_attachments`（JSONB）只保存元数据 `[{asset_id, mime, size, detail}]`，不保存 base64/本地路径；`GET .../messages` 返回元数据，前端 `UserImageAttachments.vue` 通过 `/api/assets/sign` 重新签名渲染。后续轮次把历史中仍可读的图片重新解析为多模态内容一并发给模型；已删除资产仅保留文本。
- **能力约束**：`LLMConfig.supports_vision` 默认 `true`，模型配置后端可返回 `supports_vision=false`；此时带图请求返回 400 `vision_not_supported`。前端 `AgentChat.vue` 支持选择/粘贴图片（`useImageAttachments` 立即上传，单张 ≤2MB、最多 4 张）、缩略图 chip 预览、上传中禁用发送、用户气泡与历史图片展示；简历页输入流程保持不变。

### 3.14 结构化输出校验

- **声明**：`AgentSpec` 新增可选 `response_schema: dict | None` 与 `structured_retries: int = 1`；`ChatBody` 可选同名请求字段覆盖（`structured_retries` 范围 0..5）。`response_schema` 序列化 ≤ 8KB，进入运行前由 `framework/structured_output.py` 做语法校验，非法返回 400 `invalid_response_schema` 且不创建运行。
- **Schema 子集校验器**：内置无第三方依赖校验器，覆盖类型（含类型数组）、`required`/`properties`/`additionalProperties`/`items`/`enum`，并支持本地 `$ref`、`allOf/anyOf/oneOf` 与常见长度/数值边界；`validate_structured_output` 严格解析 JSON（拒绝代码块包裹、NaN/Infinity）并返回错误路径。
- **response_format**：`LLMConfig` 新增 `response_format`、`supports_response_format`；运行时在 `_make_runtime` 按 schema 生成 OpenAI json_schema 参数并设置到本次运行的配置副本（不影响标题/推荐等辅助调用），`_request_params` 仅在供应商支持时下发；`ResilientGateway` 的 retry/fallback `replace` 自动保留。
- **图内重试**：`model_node` 在无工具调用的最终回复上校验；失败且剩余重试次数时向图状态追加带唯一 id 的纠正指令 `HumanMessage`（含错误摘要与 Schema），置 `structured_retry_pending` 路由回 `model` 节点重新调用模型；每次调用照常累计 metrics、usage 与 `assistant_message` 事件。成功或重试耗尽后用 `RemoveMessage` 清理纠正指令与无效尝试消息，避免污染后续轮次。
- **结果与失败语义**：成功时 `AgentResult.structured_output` 携带解析结果，应用层写入 `messages.structured_output`（JSONB）并放进同步响应 payload、SSE `done` 帧与 `GET .../messages`。重试耗尽时 `stop_reason="structured_output_invalid"`（`StopReason` 与 `RunStore` 终态集合同步扩展，`agent_runs.status` 可直接落库），`reply` 为固定中文提示、`diagnostics.structured_output_error` 合并进运行 metrics 与响应 `structured_output_error`；该终态不生成标题/建议动作/memory/自动 checkpoint。流式运行中失败尝试的增量已输出且不回滚。
- **持久化**：Alembic revision `e1a2b3c4d5e6`（基于 `d9e0f1a2b3c4`）为 `messages` 增加可空 JSONB `image_attachments` 与 `structured_output`，旧消息不回填；支持降级回滚。

### 3.15 工具层成熟度（并发、缓存、幂等、超时重试、版本与 OpenAPI）

- **并行工具执行**：一条 assistant 消息返回多个 `tool_calls` 时，若批内每个调用都满足“只读/非破坏性、非写工具名启发式、审批策略不要求审批、prompt-security 审批底线未触发、sink 策略为 `allow`、工具已解析且参数为 JSON 对象”，`execute_tools` 使用 `asyncio.gather` 并发执行整批；结果消息、`executed_tools`、`tool_call`/`tool_result` 事件始终按原始调用顺序输出（每调用仍保持 call→result 配对），等待模型的消息顺序也不变。任一调用需要审批、被阻断、是写/破坏性工具、包含未知工具/非法参数或 `delegate`/`handoff` 时，整批回退到原有逐条顺序执行，审批 interrupt/resume 与取消语义不变。并发批次观测：`tool_batches_total{mode="parallel"}`、`tool_batch_duration_seconds`、`diagnostics.tool_execution.{parallel_batches,parallel_calls,last_batch_duration_ms}`，结果 `meta.parallel_batch` 标记批大小。
- **只读结果缓存**：`Settings.tool_cache_ttl`（`AGENT_TOOL_CACHE_TTL`，默认 60 秒；≤0 关闭）与 `AGENT_TOOL_CACHE_MAX_ENTRIES`（默认 256，进程内有界 LRU）控制进程内缓存。键为 `(session_id, tool_name, 规范 JSON 参数, source, trust, version)`；仅缓存成功（`Observation.ok=True`）的只读、非破坏性工具结果（`is_read_only_tool`：破坏性/写工具名优先 fail-closed，其次显式 `ToolSpec.read_only`，未声明时按非破坏性/非写推断）。写/破坏性工具、审批受限调用（运行时以 `use_cache=False` 调用）、被拒绝/阻断/中断调用不读也不写读缓存；失败/超时结果不缓存；只读工具返回 `untrusted` 结果仍按会话缓存（键包含 trust/source 且仅限当前会话，数据块信任封装在缓存前后保持不变）。同会话任意写工具实际执行后（无论成功或失败）清空该会话读缓存。命中时 `Observation.meta.cache_hit=true`、`tool_cache_total{result="hit"}`；未命中记录 `miss`、成功写入记录 `store`；`diagnostics.tool_execution.cache_hits` 累计。缓存为单进程内存，多 worker/重启不共享，只作为短 TTL 加速。
- **写工具幂等**：`ToolSpec.idempotent: bool = False`。为 `true` 时，成功结果按 `(session_id, tool_name, 规范 JSON 参数, source, trust, version)` 存入进程内幂等缓存（TTL 同 `tool_cache_ttl`），重复相同调用直接返回缓存 `Observation` 并标记 `meta.idempotent_replay=true`（`tool_cache_total{result="replay"}`），不会再次执行工具源；失败结果不记录。审批在幂等查询之前评估：运行时仍会先按策略/底线/sink 触发审批，用户批准后才可能重放，因此不会绕过审批；拒绝/取消不产生执行也不重放。非幂等写工具不重放、默认不重试传输错误。幂等缓存与读缓存同为进程内存储，跨 worker/重启不保证去重（上游写接口仍应自带幂等键/唯一约束）。
- **超时与重试**：每次工具调用以 `asyncio.wait_for` 包裹；超时取 `ToolSpec.timeout_seconds`，未声明时回退 `Settings.tool_timeout_seconds`（`AGENT_TOOL_TIMEOUT_SECONDS`，默认 60 秒；≤0 表示不设超时）。重试仅针对只读工具或显式 `idempotent=True` 工具，且只重试瞬态传输错误（`httpx.TransportError` 含传输层超时、`ToolProxyError`、`ConnectionError`/`OSError`）；`asyncio.wait_for` 触发的单次硬超时直接映射错误 Observation、不叠加重试；次数与退避由 `AGENT_TOOL_MAX_ATTEMPTS`（默认 3）、`AGENT_TOOL_BACKOFF_BASE_SECONDS`（默认 0.2）、`AGENT_TOOL_BACKOFF_MAX_SECONDS`（默认 2.0）配置。非幂等写工具只尝试 1 次；`ToolAuthError` 与任意非传输异常（如代码 bug 的 `RuntimeError`）仍原样向上抛出，保持既有 401/500 映射。超时与重试耗尽的传输异常映射为可读 `Observation(ok=False)`（`meta.error_kind="timeout"|"transport_error"`、`attempts`、`retries`、超时含 `timeout_seconds`），模型可据此自纠而不使整次运行崩溃；成功前发生过重试时也记录 `attempts/retries`。`tool_retries_total{tool}` 记录重试次数，`diagnostics.tool_execution.{timeouts,retries}` 汇总；工具源自身（如 `RestMcpProxySource.execute`）仍按原有契约抛出传输/认证异常，便于应用层发现阶段映射 502/401。
- **工具版本与 Schema 演进**：`ToolSpec.version: str | None` 仅作元数据，**不进入** `to_openai()` 的 function schema，避免改变模型缓存前缀；版本出现在 `GET /api/agents` 的 `tool_versions` 与 `tool_specs`、`tool_call`/`tool_result` 事件 `meta.tool_version` 以及缓存键中。兼容规则：工具名是稳定标识，参数新增应为可选字段、未知扩展字段在 JSON Schema 与 OpenAPI 文档解析中保留或忽略而不报错；破坏性参数变更/必填变更应提升 `version` 或改用新工具名，不能依赖模型区分同名版本。`parameters` 中的任意 JSON Schema 扩展关键字原样透传。
- **OpenAPI 3 自动注册**：`framework/openapi.py`（`OpenApiToolSource`，兼容导入 `framework/openapi_tools.py`）解析 OpenAPI 3 JSON（dict 或字符串），每个 operation 生成 `ToolSpec`：名称取 `operationId`（非法字符归一为 `_`），缺失时取 `<method>_<path>`；`description` 取 `description`/`summary`；path/query/header 参数与 JSON requestBody 的 object 属性合并为单个 JSON Schema（非 object body 使用独立 `body` 字段）；`version` 取 `x-tool-version` 或 `info.version`。GET 标记 `read_only=True`、`destructive=False`，非 GET 标记 `destructive=True`、`read_only=False`（因而默认需要审批、不并发、不缓存）。执行使用 `httpx.AsyncClient`（可注入 `MockTransport` 测试）拼接 `servers[0].url` 或 `openapi_base_url`，替换 path 参数、附加 query/header、仅非 GET 发送 JSON body，并使用显式 `auth_token`/`auth_header`、`headers` 或 Settings 的 `AGENT_OPENAPI_AUTH_*`/`AGENT_OPENAPI_HEADERS_JSON`；用户 JWT 不会自动作为 OpenAPI 令牌。HTTP ≥400 与缺参返回可读 `Observation(ok=False)`，网络传输错误交给运行时重试映射；结果按 `untrusted` 数据块封装。注册方式：设置 `AGENT_OPENAPI_TOOLS_JSON`（内联 JSON）或 `AGENT_OPENAPI_TOOLS_URL`（延迟拉取），可配合 `AGENT_OPENAPI_ALLOW`/`AGENT_OPENAPI_DENY`（逗号分隔，大小写敏感）；应用启动后把工具源追加到各 agent 的 `ToolBinding`，仍受既有 allow/deny 过滤。也可由部署代码设置 `app.config["OPENAPI_TOOL_SOURCE"]` 注入已构造的源（测试/自定义传输）。限制：不实现 OAuth2 授权码流程、外链 `$ref`、非 JSON 请求体（multipart/form）与复杂 query 序列化；仅在当前进程内发现与执行。
- **MCP 凭据透传**：既有链路保持为 `ToolContext.token`（用户 JWT）→ `RestMcpProxySource` 的 `Authorization: Bearer <token>` → Tool Bridge `/api/tools` 与 `/api/tools/<name>/call` → Tool Bridge 以同一令牌调用 Hub Server MCP；令牌按 `(MCP URL, sha256(token))` 隔离会话池，不写入日志。可选附加静态头：`RestMcpProxySource(extra_headers=...)`、`ToolContext.extra["mcp_headers"]` 与 Settings `mcp_extra_headers`（`AGENT_MCP_EXTRA_HEADERS_JSON`，JSON 对象且值均为字符串）会合并到发往 Tool Bridge 的请求头；`Authorization` 始终由用户 JWT 覆盖，静态头不能冒充或替换用户身份。当前 Tool Bridge 只把用户 JWT 转发给上游 MCP Server，不转发任意附加头；因此这些静态头仅用于 Tool Bridge/前置代理扩展，不支持为第三方 MCP 配置全局 OAuth 或每用户独立上游凭据；需要时应在 Tool Bridge/Hub Server 侧做显式、受审计的凭据管理，也不要把全局令牌写入共享配置。

### 3.16 提示词版本化、发布、A/B 实验与回滚

- **数据模型**：`prompt_versions`（`id, agent_name, version, system_prompt, status(draft|published|archived), notes, label, created_by, created_at, published_at, archived_at`；`(agent_name, version)` 唯一，部分唯一索引保证每 agent 最多一个 `published`）与 `prompt_experiments`（`id, agent_name, name, variant_a_version_id, variant_b_version_id, traffic_b_percent(0..100), status(draft|active|stopped), created_by, created_at, updated_at`；部分唯一索引保证每 agent 最多一个 `active`）。迁移 revision `f2a3b4c5d6e7`（基于 `e1f2a3b4c5d6`），支持 downgrade 回滚。
- **运行时解析（`agent_runtime/prompts/registry.py`）**：每次运行在 workspace/knowledge/skills/web_search/security 提示词组装**之前**解析一次生效 system prompt：
  1. 存在 `active` 实验：按 `sha256("<experiment_id>:<session_id 或 user:<user_id>>")` 前 8 字节大端对 100 取模，小于 `traffic_b_percent` 取变体 B，否则 A；同一会话（优先）或用户在同一实验内结果稳定；
  2. 否则存在 `published` 版本：使用该版本正文；
  3. 否则回退 preset `AgentSpec.system_prompt`。
  只替换 `system_prompt`，其余 AgentSpec 字段仍来自 preset；编排（`planning`）为子 agent 使用同一会话解析后的注册表。
- **诊断与可观测性**：解析结果以 `prompt_source`（`preset`/`published`/`experiment`）、`prompt_version_id`、`prompt_version`、`prompt_variant`、`prompt_experiment_id`、`prompt_experiment_name` 写入 `AgentResult.diagnostics`，再由 `_finish_run_with_diagnostics` 合并进 `agent_runs.metrics`；同步/流式/审批恢复路径一致。
- **缓存与降级**：`PromptResolver` 按 agent 缓存快照（默认 TTL 5 秒），管理 API 的发布/回滚/实验启停会立即失效对应 agent 缓存；多 worker 其他进程最迟 TTL 后生效。查询包在 SAVEPOINT 中，数据库异常时记录 warning 并回退 preset（fail-open），诊断标记 `prompt_fallback_reason="db_error"`，不阻塞对话。
- **状态机与发布/回滚**：草稿可编辑/删除；发布目标版本会把旧发布版本归档；发布/回滚会自动停止该 agent 的 active 实验，确保切换立即生效。回滚等价于重新发布历史版本；没有独立回滚表。
- **实验校验**：变体必须存在、属于同一 agent、互不相同且不能是草稿（`published`/`archived` 可用）；`traffic_b_percent` 必须为 0..100 整数；仅允许一个 active，冲突返回 409。停止实验后运行时回到当前 `published` 版本。
- **管理 API 与审计**：`/api/admin/prompts*`（仅管理员）；登录用户只读 `/api/prompts`（仅元数据，不含正文）。版本创建/编辑/删除/发布/回滚与实验增删改/启停均写入 `audit_logs`（`prompt.version_*` / `prompt.experiment_*`），`detail` 不包含提示词正文。前端管理员菜单「提示词版本」页 `/prompts` 提供草稿、发布/回滚、实验启停操作。

### 3.17 输出安全（内容审核、PII/密钥脱敏）与引用强制校验

模块 `agent_runtime/output_safety.py` 与 `agent_runtime/citations.py`；在 `model_node` 生成最终回复/流式增量时统一执行，覆盖同步、SSE、简历与编排子运行。

#### 输出安全流水线

- **处理顺序**：先按启用类别做确定性脱敏（PII/密钥），再执行审核检查（禁用词/模式、密钥探测、长度上限、可选外部审核端点），最后按 `AGENT_OUTPUT_MODERATION_ACTION`（`block` / `redact` / `warn`，默认 `block`）决定最终回复。`AGENT_OUTPUT_SAFETY_ENABLED=false` 时整条流水线与流式脱敏关闭；`AGENT_OUTPUT_MODERATION_ENABLED=false` 只关闭审核，脱敏仍生效。
- **内置脱敏类别**（`AGENT_OUTPUT_REDACTION_CATEGORIES`，逗号分隔；默认全部启用；`none` 表示全关；`AGENT_OUTPUT_REDACTION_ENABLED=false` 总关）：`api_key`（`sk-`、`ak_`、`Bearer`、`Authorization` 头）、`jwt`（`eyJ...` 三段）、`password`（`password: ...`、JSON 键值、环境变量式 `*_API_KEY=`、中文 `密码：` 等，保留键名只替换值）、`email`、`phone`（大陆手机号与带国际区号格式）、`cn_id`（18 位身份证号）、`credit_card`（13–19 位且通过 Luhn 校验）。占位符为 `[REDACTED_<CATEGORY>]`（如 `[REDACTED_EMAIL]`、`[REDACTED_API_KEY]`、`[REDACTED_PASSWORD]`、`[REDACTED_CN_ID]`、`[REDACTED_CREDIT_CARD]`）。URL 内的邮箱/电话/证件/卡号不脱敏；普通代码、日期与版本号不会被误伤；重复脱敏幂等。
- **审核检查**：`AGENT_OUTPUT_BLOCKLIST_TERMS`（逗号分隔，大小写不敏感）与 `AGENT_OUTPUT_BLOCKLIST_PATTERNS`（换行或字面量 `\n` 分隔的正则，启动时 fail fast 校验）；密钥探测（默认由脱敏直接替换；当对应类别脱敏被关闭时升级为审核违例）；`AGENT_OUTPUT_MAX_CHARS`（默认 0 = 不限制）；可选外部审核端点 `AGENT_OUTPUT_MODERATION_ENDPOINT`（`POST {"text", session_id?, run_id?, agent?, user_id?}`，期望 `{"flagged": bool, "categories"?: [...], "reason"?: str}`，可选 `AGENT_OUTPUT_MODERATION_API_KEY` 以 `Authorization: Bearer` 发送，超时 `AGENT_OUTPUT_MODERATION_TIMEOUT` 默认 5 秒）。外部端点收到的是脱敏后的文本。
- **失败模式**：外部审核超时/网络/响应异常时，`AGENT_OUTPUT_MODERATION_FAILURE_MODE=open`（默认）降级放行并在元数据标记 `degraded=true`；`closed` 强制拦截整段回复。内部确定性检查不依赖网络。
- **动作语义**：`block`（默认）用固定中文文案「抱歉，该回复因包含不合适或敏感内容，已被安全策略拦截。」替换回复，运行仍以 `stop_reason="completed"` 结束；`redact` 用 `[REDACTED_BLOCKED]` 替换禁用词/模式命中并执行脱敏/截断；`warn` 保留回复仅记录元数据与原因。事件只记录安全标签（`output_blocked` / `output_redacted`，含 `categories`、`reasons`，不含命中原文本）；`output_safety` 元数据写入 `AgentResult.diagnostics`、同步响应与 SSE `done`、`agent_runs.metrics`；拦截同时写入 `audit_logs`（`action="output.blocked"`，`resource_type="session"`，仅记录 agent/run/类别/原因标签）并累计 `output_safety_total`。事件 `assistant_message` 与 `tool_result` 不落敏感原文；`AGENT_OUTPUT_REDACT_TOOL_OBSERVATIONS=true`（默认 false）时工具观察在进入模型上下文前也做脱敏（文本/meta/data）。
- **流式语义与权衡**：`model_node` 的正文增量经 `StreamingRedactor` 做确定性脱敏后再下发：尾部可能继续增长的 ASCII token、数字/电话/卡号链、敏感关键字前缀与禁用词前缀会短暂回退缓冲，保证密钥/PII 不被分片切开泄漏；正常流结束时 `flush()` 输出尾部，因此已脱敏文本的增量拼接与最终 `reply` 一致。审核 `block` 只能在完整回复后判定，**已下发的增量无法撤回**（与结构化输出失败一致）；禁用词字面量会在流式阶段被替换为 `[REDACTED_BLOCKED]`，正则禁用模式仅在最终判定阶段生效。`done`/历史/`messages` 只保存最终拒绝文案、脱敏后文本与安全元数据。`reasoning` 事件在写入事件流前经旧凭据规则 + PII 脱敏，`messages.reasoning` 与响应保持原有凭据脱敏行为。

#### 引用强制校验

- **触发条件**：`AGENT_CITATIONS_MODE`（`off` / `warn` 默认 / `strict`）。`require_citations` 可在 `ChatBody`（单次请求，`true`/`false` 可覆盖）或 `AgentSpec` 上声明；未显式声明时，`AGENT_CITATIONS_REQUIRE_FOR_TOOLS=true`（默认）且本轮 `search_knowledge` / `web_search` / `read_url` 返回了来源才要求引用。无来源且未显式要求时不校验。
- **来源提取**：`execute_tools` 从 `Observation.meta` 提取并存入图状态 `citation_sources`：知识库按 `chunks` 顺序生成 `[n] 文件名`；`web_search` 取 `results[].url/title`；`read_url` 取返回 URL。审批恢复后从 checkpoint 沿用同一来源集合。
- **可接受格式**：知识库来源接受编号引用 `[n]`、`【n】`、`[1,2]`、`[1-2]` 或 `《文件名》`；联网来源必须出现工具实际返回的原始 URL（通常为 Markdown 链接），编造 URL 不算引用。
- **结果与行为**：校验结果写入 `diagnostics.citations = {required, ok, missing, cited, sources, retried}`，同步/SSE payload 带 `citations`，`agent_runs.metrics` 持久化同一份元数据，并累计 `citation_checks_total{agent,required,ok}`；缺少引用时写 `citations_missing` 事件（不包含回答原文）。`warn` 模式不改回答；`strict` 模式在存在来源且 `AGENT_CITATIONS_RETRIES`（默认 1，范围 0..3）仍有额度时追加一条中文纠正指令 `HumanMessage` 重试，成功或耗尽后清理重试消息（与结构化输出重试一致）；重试耗尽仍缺少时在回复末尾追加固定中文提示「[引用校验] 回答中未检测到与检索来源匹配的引用，相关内容可能未基于检索结果。」。结构化输出（启用 `response_schema`）时只记录校验结果与事件，不追加提示/重试以免破坏 JSON。
- **开关与回滚**：`AGENT_CITATIONS_MODE=off` 完全关闭校验；`AGENT_CITATIONS_REQUIRE_FOR_TOOLS=false` 关闭“工具检索自动要求”，仍可通过请求/agent 显式开启。

### 3.18 会话体验：搜索、导出、分享与引用跳转（变更 K）

- **后端模块**：
  - `session_search.py`：在“自有工作区 + 共享成员工作区（viewer/editor）”内搜索会话；标题或消息内容 `ILIKE`（对 `%`/`_`/`\` 做字面转义），标题命中优先、其次 `updated_at desc`；返回上下文 `snippet`（危险控制字符清理 + `redact_secrets`）与 `match_count`（命中消息数 + 标题命中 1）。空查询固定 400 `invalid_query`，`limit` 1..50、`offset` >=0；不依赖全文索引扩展。
  - `session_export.py`：Markdown/JSON 导出共享构建与渲染；输出会话元数据、user/assistant 消息、可选 reasoning/结构化输出、当前用户反馈、引用来源与工具事件摘要；所有文本统一复用 `redact_secrets`，工具参数/结果截断为摘要；下载文件名仅使用安全 ASCII 字符。
  - `session_share_links.py` + `session_share_links` 表（revision `f2b3c4d5e6a7`，基于 `e1f2a3b4c5d6`）：只存令牌 SHA-256 哈希，支持过期、撤销与父会话级联删除；公开 transcript 只输出 user/assistant 的 `role/content/created_at` 与 `citations`，不输出 reasoning、工具消息/参数、审批细节、事件、指标或内部 id。链接是持有者能力：创建时校验 editor+，之后不再随工作区权限变化重查；工作区成员变化不会自动吊销，需显式撤销/过期/删除会话。
- **引用元数据**：知识库 `search_knowledge` 的 `ToolResultEvent.meta.chunks` 经 `citations.py` 归一化后：
  - 写入工具结果 checkpoint 的 `state.citations`（`GET .../checkpoints` 返回 `citations` 字段）；
  - 在 `GET .../messages` 中作为 assistant 消息的 `citations` 返回（无引用时省略字段，保持既有响应兼容）；
  - 导出与公开分享复用同一映射。同一条 assistant 消息若多次检索，按出现顺序合并去重并重新编号（模型引用编号通常对应最近一次检索，属于已知限制）。
- **前端**：
  - 会话侧栏集成搜索框（`useSessionSearch` 300ms 防抖、请求代次防竞态），按当前工作区与 agent/全部范围调用 `/api/sessions/search`，展示标题、上下文片段与命中次数；清空搜索或按 Esc 恢复普通会话列表，点击结果沿用 `open-session` 导航。
  - 会话头部 `ChatControlsBar` 增加 `SessionActions`：导出菜单（Markdown/JSON 经 `requestBlob` 下载）与只读分享弹窗 `ShareDialog`（可选有效期、创建后一次性复制、脱敏列表含已撤销状态、撤销）。明文链接仅在创建时显示一次。
  - 引用跳转：`MessageBubble` 在 assistant 回答下方渲染 `CitationSources`（每项带 `id="citation-<key>-<n>"` 与 `tabindex=-1`）；`MarkdownView` 将正文中的 `[n]`（仅当存在对应来源，跳过代码块与已有链接）替换为 `a.citation-link`，点击滚动、聚焦并短暂高亮对应来源（`citations.js` 纯函数 + DOM 辅助）。
  - 公开分享页：路由 `/shared/:token` 标记 `meta.public`，跳过登录守卫且不渲染登录态顶栏；`SharedSessionView` 以只读布局展示标题、元信息、消息与引用来源，404/失效统一提示“分享链接不存在或已失效”。
- **权限与校验**：搜索按工作区角色隔离且 admin 无隐式访问；导出 viewer+；创建/撤销分享 editor+；无访问/跨用户/agent kind 不匹配统一 404（不泄漏存在性）；非法参数 400/422。分享创建与撤销写入 `audit_logs`（`session_share_link.created` / `session_share_link.revoked`，不含令牌）。

### 3.19 会话引用、运行中补充要求与回归用例

- **消息级会话引用**：`session_refs.py` 扩展 `selected_messages: {session_id: [message_id]}`；未提供时沿用最近消息模式，提供时校验消息属于被引用会话且角色为 user/assistant，按原文顺序注入并继续应用字符预算（超预算从较新所选消息向前保留并标记 `truncated`），同时输出 `tokens`（复用 `context.tokens.estimate_tokens`）。`ChatBody.session_ref_messages` 接收自定义选择；`POST /api/agents/<name>/chat/session-refs/preview` 与发送共用解析函数；`messages.session_refs` 快照保存 `{session_id, title, messages, chars, tokens, truncated}`（旧 `{session_id, title}` 快照仍可读取）。
- **运行中补充要求（mid-run steering）**：`agent_stearings` 表与 `steering.py` 维护状态机，使用条件 UPDATE 解决撤回与生效竞态。`ctx.extra["steering_hook"]` 在 `model_node` 调用模型前与 `execute_tools` 启动下一工具/并行批次前被调用，消费 pending 记录、追加带唯一 id 的 `HumanMessage` 并清空 `pending_tool_calls`；图状态新增 `step_count`（模型调用步数，1 起）记录 `applied_step`。事件新增 `steering_submitted` / `steering_applied` / `steering_withdrawn` / `steering_unapplied`；运行终态会把残留 pending 标记为 `unapplied`。首版仅单 Agent 多步只读任务，`planning` 拒绝提交；并行批次不中途打断。
- **点踩反馈回归用例**：管理员页面 `/feedback-regression` 消费 `GET /api/admin/feedback/export`，在浏览器端裁剪上下文并填写参考答案与确定性规则（`equals` / `contains` / `regex`），本地判定旧回答失败且参考答案通过后下载带 `expected` 的 JSONL；`input.messages` 只保留原题与上下文，旧回答/参考答案留在评分侧 `metadata`（`bad_answer` / `reference_answer` / `regression_rule`）。后端导出仍保持 `expected: null`，不持久化人工编辑的回归用例。

## 4. 数据表（Alembic）

| 表 | 用途 |
|---|---|
| `workspaces` | 用户可见的一级工作区：`(user_id, name)` 唯一、部分唯一索引保证每用户一个 `is_default` |
| `agent_runs` | 运行生命周期、取消标记、用量；部分唯一索引保证单会话互斥 |
| `agent_events` | 完整事件流（user/assistant/tool_call/tool_result/error/finish/handoff，以及审批/checkpoint/压缩/memory/输出安全 `output_blocked`/`output_redacted`/`citations_missing` 与 `steering_submitted`/`steering_applied`/`steering_withdrawn`/`steering_unapplied` 事件） |
| `agent_checkpoints` | 产品级 checkpoint：LangGraph thread/checkpoint id、消息/事件游标与领域快照 |
| `agent_approvals` | 工具审批：pending/approved/rejected/expired/cancelled、暂停 thread、加密令牌 |
| `session_summaries` | 上下文摘要：每会话一条 active、版本与覆盖游标 |
| `agent_memory_settings` | 每用户 memory 总开关（memory 条目本身在 LangGraph Store） |
| `agent_files` | 数据库版 FileStore（按会话隔离） |
| LangGraph 自有表 | `checkpoints` / `store` 等由 `agent_runtime.setup_langgraph` 初始化 |
| `model_configs.context_window` | 模型上下文窗口（由供应商 `/models` 自动解析，取不到按已知模型/供应商预设兜底），供压缩预算使用 |
| `skills` | 用户上传技能：元数据、正文、frontmatter、私有/共享 |
| `skill_files` | 技能包附属资源（按技能隔离，二进制存储） |
| `session_skills` | 会话-技能绑定与选择顺序（`position`） |
| `knowledge_bases` | 私有/共享知识库与 embedding 模型信息 |
| `kb_documents` | 原始文档、状态（queued/ingesting/ready/failed/cancelled）与切块数 |
| `kb_jobs` | 异步入库任务：status/attempts/progress/error/cancel_requested/时间戳，document_id 唯一 |
| `kb_chunks` | 切块正文、标题路径、`vector(1024)` 向量与 HNSW 索引 |
| `session_knowledge_bases` | 会话-知识库绑定与选择顺序 |
| `kb_answer_watches` | 未答问题关注：`(user_id, message_id)` 唯一、`kb_id`/`session_id`/`question`、状态 `pending`/`notified`/`cancelled`、`checked_document_ids` 与 `evidence` JSONB（revision `c7d8e9f0a1b2`） |
| `agent_stearings` | 运行中补充要求：`run_id`/`session_id`/`agent`/`content`、状态 `pending`/`applied`/`withdrawn`/`unapplied`、`applied_step` 与时间戳（revision `d8e9f0a1b2c3`） |
| `message_feedback` | 用户对 assistant 消息的反馈：`(message_id, user_id)` 唯一、rating/comment、级联随消息/会话删除 |
| `scheduled_tasks` | 定时任务：5 字段 UTC cron、enabled、加密 access/refresh 令牌、next_run_at/last_*；索引 `(enabled, next_run_at)` |
| `scheduled_task_runs` | 定时任务触发记录：status、run_id、result/error、起止时间 |
| `webhooks` | 入站 Webhook：密钥哈希 + 前缀、加密 access/refresh 令牌、enabled、revoked_at |
| `webhook_deliveries` | Webhook 投递队列与结果：status、run_id、error、payload |
| `batch_jobs` / `batch_items` | 批量运行批次与条目：条目状态/run_id/result/error/options |
| `workspace_members` | 工作区共享成员：`(workspace_id, user_id)` 主键/唯一，`role` 为 editor/viewer，随工作区级联删除 |
| `api_keys` | 服务 API Key：`key_hash` 唯一、`prefix`（明文前 8 位）、`scopes` JSONB、创建时 `username`/`role` 快照、`last_used_at`/`revoked_at` |
| `session_share_links` | 会话只读分享链接：`session_id` 外键级联删除、`created_by`、`token_hash` 唯一（仅哈希，无明文）、`expires_at`/`revoked_at`/`created_at`；索引 `session_id`、`created_by`（revision `f2b3c4d5e6a7`） |
| `audit_logs`（Agent Runtime 库） | 治理审计：`user_id`、`actor_type`、`action`、`resource_type`/`resource_id`、`detail` JSONB；索引 `created_at`、`user_id` |
| `audit_logs`（Hub Server 库） | Hub Server 治理审计（模型配置保存/轮换、用户角色变更/删除）；索引 `created_at`、`user_id` |
| `model_configs.api_key_secondary_cipher` | 模型备用 Key 密文（Fernet，可空），仅用于无停机轮换；运行期默认使用主 Key |
| `prompt_versions` | 提示词版本：按 `(agent_name, version)` 唯一，状态 draft/published/archived，部分唯一索引保证每 agent 最多一个 published；记录 notes/label、创建者与发布/归档时间 |
| `prompt_experiments` | A/B 实验：两个变体版本外键、`traffic_b_percent`（0..100 约束）、状态 draft/active/stopped，部分唯一索引保证每 agent 最多一个 active |

`sessions` 额外保存 `langgraph_thread_id`、`workspace_id`（NOT NULL 外键）与 `updated_at`
（消息写入时刷新，供会话列表排序）；`messages` 只存最终 user/assistant 问答，
工具中间消息与状态只在 `agent_events` 和 LangGraph checkpointer 里。`messages` 另含
`image_attachments`（用户消息图片附件元数据 JSONB）与 `structured_output`（assistant
结构化输出 JSONB），均为可空列，由 revision `e1a2b3c4d5e6` 添加；`session_refs` JSONB 保存
用户消息的会话引用快照（revision `d7e8f9a0b1c2`），现已扩展为包含实际引用消息、字符数、
Token 与截断标记的完整快照。

## 5. Workspace 与内置工具

- 目录：`<AGENT_WORKSPACE_ROOT>/<user_id>/workspaces/<workspace_id>`，0700。
  同一工作区的所有会话解析到同一目录并共享文件；不同工作区/用户互不可见。
- 路径必须 resolve 后位于工作区根内；拒绝绝对路径、`..`、越界符号链接。
- 单文件 / 单工作区总字节 / 单工作区文件数有配额（作用域从旧“每会话”改为“每工作区”）。
- **默认关闭**：只有 `AGENT_WORKSPACE_TOOLS_ENABLED=true` 且 agent preset 的
  `workspace_tools=true` 时才向模型暴露；chat/resume 也按配置启用（默认仍关闭，受 sandbox 隔离与审批约束）。
- 工作区文件浏览 API 与工作区工具开关**解耦**：开关关闭时仍可列表/上传/下载/删除文件，
  只是模型看不到 Terminal/FileEditor/Glob/Grep。

### 5.1 通过 sandbox 容器执行（启用时）

启用工作区工具后，**进程内执行不再是生产执行路径**。`SandboxToolSource` 只做
facade：把 `user_id`、`workspace_id`（必填；`session_id` 仅用于审计）、工具名和参数
发给 `sandbox` 服务（`POST http://sandbox:8000/v1/tools/<tool>`，带内部
`X-Sandbox-Token`），由 sandbox 在工作区容器内执行 Terminal / FileEditor / Glob / Grep。

- 隔离单元：容器键固定为 `(user_id, workspace_id)`；同一工作区的会话复用同一容器与
  `/workspace` 挂载，不同工作区使用不同容器。**不保留旧会话作用域容器**。
- 服务与网络：sandbox 是独立 compose 服务，不发布宿主机端口，只监听 compose 网络；
  未被 gateway 反向代理。
- 容器规格：固定镜像 `agent-hub-sandbox:local`；`--network none`（无互联网、无
  compose 服务、无宿主机端口）、`--read-only` 根 + `--tmpfs /tmp`、非 root
  （1000:1000）、`--cap-drop ALL`、`no-new-privileges`，并限制 pids / 内存 / CPU /
  单次执行超时 / 输出大小。
- 文件系统：只挂当前工作区目录（`volume-subpath=<user_id>/workspaces/<workspace_id>`），
  不挂宿主目录、其他工作区目录或 Docker socket；文件工具仍拒绝 `..`、绝对路径和符号
  链接越界。
- 生命周期：按 `(user_id, workspace_id)` 复用容器；空闲超过 `SANDBOX_IDLE_SECONDS`
  回收，超过 `SANDBOX_MAX_CONTAINERS` 按 LRU 回收；容器 labels 带
  `user_id` / `workspace_id` / `session_id`，便于工作区删除与保留期清理。
- 安全边界：只有 sandbox 服务持有 `/var/run/docker.sock`（高权限，等同宿主机 Docker
  控制权），agent-runtime 不持有；Docker socket 只应在受信任的宿主机部署。
- 部署顺序：**先升级 sandbox，再升级 agent-runtime**。sandbox 要求请求携带
  `workspace_id` 且不接受旧会话作用域；滚动升级窗口内旧 agent 的工作区工具会失败，
  不会回退到进程内执行。
- 失败降级：sandbox 不可达、容器启动失败或 Docker API 出错时，工作区工具返回可读的
  `ok=false` 观察，聊天 / 知识库 / 技能主流程继续可用；**不会静默回退到进程内执行**，
  也不允许在未配置 sandbox URL 时启用工作区工具（启动失败）。

配置（compose 已注入）：工作区与 sandbox 相关变量的默认值和说明见 [`operations.md`](operations.md#环境变量)。

> 仍非 VM/Firecracker 级多租户隔离；无网络的容器无法 `curl`/`wget`/访问外部服务，
> 需要联网的操作应改用 Tool Bridge / MCP 工具。

### 5.2 存储布局、回填与旧目录下线

- 布局：`<AGENT_WORKSPACE_ROOT>/<user_id>/workspaces/<workspace_id>`；目录按需创建并设为
  0700，路径中的每一层都拒绝符号链接。
- Alembic 回填（`agent-runtime` 库）：创建 `workspaces` 与部分唯一索引；给 `sessions`
  增加可空 `workspace_id` / `updated_at`；按 `DISTINCT sessions.user_id` 插入默认工作区并
  回填已有会话；最后把 `workspace_id` 设为 NOT NULL 并加 FK/索引。升级后旧会话继续对话，
  历史消息保留。
- **旧按会话目录不迁移、不读取**：本变更不把 `<root>/<user_id>/<session_id>/` 复制到新布局，
  新版本也不提供兼容读取路径；升级后这些旧文件不属于任何工作区。仓库**不存在**
  `migrate_legacy_workspaces` 之类的迁移脚本，也没有 `legacy/<session_id>/` 目录约定。
- 运维处理：升级前备份数据库与工作区命名卷；确认不再需要旧文件后，由运维手动备份/删除旧目录。
  保留清理脚本不会删除仍存在的用户工作区。
- 回滚：回滚应用并执行 Alembic downgrade（删除 `sessions.workspace_id` 与 `workspaces`）；
  旧按会话目录未被改动，回滚后仍按旧路径存在；新工作区目录可保留或由清理脚本回收孤儿。

## 6. 编排

- `delegate`：同一会话/工作区启动子运行，子事件带 `parent_run_id`，结果作为
  observation 回填父 agent。
- `handoff`：当前 agent 结束后把控制权交给目标 agent。
- 限制：深度 2、单次总模型调用 32、handoff 3 次；超限返回错误观察或
  `loop_cap`。

## 7. 环境变量

Agent Runtime 及所有服务的环境变量统一维护在 [`operations.md`](operations.md#环境变量)，本文件不再保留重复表格。工作区、审批、memory、会话标题、上下文、技能、知识库与 embedding 相关变量都在该表中。

## 8. API

完整的 Hub Server / Tool Bridge / Agent Runtime / 工作区接口与错误约定见 [`api-reference.md`](api-reference.md)。本节只保留与 agent 运行时设计直接相关的说明。

`chat` / `resume` 现已开启知识库、技能与联网搜索：统一入口 `POST /api/agents/<name>/chat` 接受 `kb_ids` / `skill_ids` / `web_search`；旧的 `/api/chat`、`/api/resume/chat` 已移除。

运行时补充说明：

- **鉴权是透传的**：agent 自己不签发令牌，登录用户请求带上 `Authorization: Bearer <access_token>`，由 agent 去 Hub Server `GET /api/auth/me` 换取用户信息，因此浏览器端把 Hub Server 的令牌直接用于 8003 即可。
- **服务 API Key**：脚本可使用 `Authorization: Bearer ak_...` 或 `X-API-Key: ak_...`；agent 只查自己的 `api_keys` 表（SHA-256 哈希）并刷新 `last_used_at`，用户身份取创建时快照（`username`/`role`），不访问 Hub Server。作用域限制按路径前缀执行（`chat`/`workspaces`/`usage`/`*`）；API Key 不能管理 API Key 自身。依赖用户 JWT 透传的模型配置拉取与工具调用在 API Key 下没有登录令牌，因此脚本场景应优先使用 Agent Runtime 自有接口，完整聊天/工具链路使用登录令牌（详见 [`api-reference.md`](api-reference.md#服务-api-keyagent-runtime)）。
- **工作区共享**：`workspace_members` 支持 editor/viewer 共享；权限校验集中在 `workspaces.permissions`，覆盖工作区、会话、消息、文件、聊天/流式运行、审批/checkpoint/上下文与会话引用。共享工作区文件目录仍按所有者布局；非成员统一 404，成员角色不足 403。
- **治理审计**：Agent Runtime 的配额变更、成员增删、API Key 创建/撤销与输出拦截（`output.blocked`）写入本库 `audit_logs`；Hub Server 的模型配置保存/轮换、用户角色变更/删除写入 Hub 库 `audit_logs`；两边管理端均提供 `GET /api/admin/audit-logs` 过滤查询，`detail` 不含密钥/令牌明文。
- **工具执行经 Tool Bridge**：简历的保存/列表/取详情/删除都经 Tool Bridge `POST /api/tools/<name>/call` 转发到 Hub Server，agent 不直连 Hub Server 的 `/mcp`。
- **模型配置**：优先用 `/settings` 保存的全局配置（存 Hub Server 的库，单份）；未配置时回退环境变量 `DEEPSEEK_API_KEY` + `deepseek-chat`。每次请求按“全局配置 + 会话覆盖”解析（经 Tool Bridge 转发、5 秒内存缓存），保存后即时生效，无需重启。
- **模型密钥轮换**：Hub Server `model_configs` 增加可空备用密钥密文（`api_key_secondary_cipher`），保存配置可写只读的 `secondary_api_key`，管理端脱敏视图展示主/备掩码与 `has_secondary_key`/`active_key_source`。`POST /api/admin/model-config/rotate-key` 可把备用 Key 提升为主 Key，或接受 `new_api_key` 直接替换；运行期仍只返回主 Key，主 Key 缺失/解密失败时才降级使用备用 Key。任何接口与审计日志均不返回/记录明文。
- **没有可用 Key 时不阻断启动**：启动照常成功，首次聊天返回 502 `{"error": "llm_unavailable"}`，提示去 `/settings` 配置（这是“运行期可配”后的语义变化）。

### 工作区接口

工作区接口、错误码、标题回退、配额与删除级联的完整说明见 [`api-reference.md`](api-reference.md#工作区接口)。

### LangGraph 运行时与新增能力

- 运行时：`framework/agent.py` 使用 LangGraph `StateGraph`（`prepare_context -> model -> execute_tools`），
  session 映射到 `langgraph_thread_id`，状态由 Postgres checkpointer 持久化；编排使用子图。
- 审批：写/破坏性工具通过 `interrupt()` 暂停，聊天返回 `status=requires_approval`，
  `POST .../approvals/<id>` 用 `Command(resume=...)` 恢复；超时默认 600s，
  超时后按拒绝恢复图并继续（令牌加密保存，决策/超时后清除）。
- Checkpoint：自动创建——每次工具调用后、上下文压缩前、审批暂停前与每轮成功结束时记录；支持回退，回退截断后续消息/事件，
  并从目标 LangGraph checkpoint 复制完整图状态到新 thread 继续。
- Memory：用户级 LangGraph Store，成功 run 后后台提炼，`/api/memories` 管理，注入受 token 预算限制。
- 补充要求：`agent_stearings` 由独立接口提交/撤回，`ctx.extra["steering_hook"]` 在模型调用前与工具/并行批次前消费；图状态维护 `step_count` 并通过 `steering_applied` 事件记录生效步骤，运行结束把残留 pending 置为 `unapplied`。
- 会话标题：首轮成功运行后（初始完成或审批完成路径）使用当前生效模型，根据首条用户消息与助手回复
  生成短标题，默认 ≤30 字符；仅当标题为空且 user 消息恰好一条时尝试一次，失败/超时只记日志并保留首条
  消息回退，不阻塞或改变聊天响应。标题持久化在 `sessions.title`，可经
  `PATCH /api/agents/<name>/chat/<sid>/title` 手动改名（trim 后 1..80 字符，非法 400）。
- 上下文压缩：模型 `context_window` 预算 + 旧工具结果清理 + 结构化累计摘要；在下一次模型调用前按阈值
  自动执行，无需用户操作。`GET .../context` 继续返回占用、阈值与 active 摘要；系统不提供手动压缩接口或按钮。
- 上下文窗口优先取供应商 `/models` 的 `context_window`（兼容 `context_length` 等扩展字段），其次已知模型/供应商预设，最后保守默认值；设置页不再要求手填，只读展示自动值。
- 会话体验（变更 K）：会话搜索 `GET /api/sessions/search`、导出 `GET /api/agents/<name>/chat/<sid>/export?format=md|json`、只读分享链接 CRUD 与公开 `GET /api/shared/sessions/<token>`；引用来源在消息/`checkpoint`/导出/公开分享中统一暴露为 `citations`，前端支持 `[n]` 标记跳转到来源锚点。详见 [`api-reference.md`](api-reference.md#会话搜索导出与只读分享变更-k) 与 §3.15。

### 异步与主动执行（定时任务、Webhook、批量运行）

- **数据模型**：`scheduled_tasks`（用户、agent、可选工作区、名称、message、5 字段 UTC cron、enabled、加密 access/refresh 令牌、`next_run_at`/`last_run_at`/`last_status`/`last_error`）、`scheduled_task_runs`（queued/running/completed/error/cancelled、run_id、result、error）、`webhooks`（密钥哈希+前缀、加密 access/refresh 令牌、enabled、`revoked_at`）、`webhook_deliveries`（queued/running/completed/error/cancelled、run_id、error、触发 payload）、`batch_jobs` / `batch_items`（批次状态/计数与逐条 run 结果；`batch_jobs` 同样保存加密 access/refresh 令牌）。迁移 revision：`f8a9b0c1d2e3`（基于 `d9e0f1a2b3c4`），refresh token 列由 `b5c6d7e8f9a0` 添加。
- **cron**：`agent_runtime/cron.py` 自带无依赖的 5 字段解析器（`*`、`*/n`、`a-b`、列表、英文月份/星期缩写；星期 0/7=周日；日与周同时受限取并集），`next_after` 按 UTC 逐分钟推进到下一个匹配点，覆盖月末/年末/闰年（含 2100 非闰年跳转）；语法错误或不可达表达式返回 400 `invalid_cron`。
- **调度 worker**：`agent_runtime/scheduler.py` 的 `SchedulerWorker` 在 app lifespan 中启动（`AGENT_SCHEDULER_ENABLED` 默认 `true`，轮询 `AGENT_SCHEDULER_POLL_SECONDS` 默认 30 秒；测试默认关闭），生命周期结束取消当前运行并标记 `cancelled`。每轮按顺序：
  1. `claim_due_tasks`：`SELECT ... FOR UPDATE SKIP LOCKED` 领取 `enabled` 且 `next_run_at <= now` 的任务，立即创建 running 运行记录并把 `next_run_at` 推进到 `now` 之后的下一触发点，多 worker 并发只触发一次；
  2. 领取 `queued` 的 `webhook_deliveries`；
  3. 领取 `queued` 的 `batch_items`（按创建时间/位置顺序串行执行，单轮上限 50 条）。
- **复用运行管线**：`_run_agent_turn` 通过 `app.state.run_agent_turn` 暴露给 worker；worker 用独立会话调用它，因此事件/用量/配额/审批/checkpoint/memory/工具与 HTTP 聊天完全一致。`requires_approval` 在后台记为错误 `requires_approval`（保留 run_id/session_id 供人工处理）。
- **鉴权提供者与自动刷新**：`app.state.auth_provider` 实现 `resolve_user(token) -> dict`；默认 `HubTokenAuthProvider` 在运行前解密令牌并调用 Hub Server `/api/auth/me`，把 401 映射为 `TokenExpiredError`、其他故障映射为 `AuthServiceError`。任务/Webhook/批次创建（或 PATCH 定时任务）时通过 Hub Server `/api/auth/background-token` 申请**各自独立的** refresh token 并加密保存；运行前 access token 失效时用该 refresh token 调 `/api/auth/refresh`，在对应资源行的 `FOR UPDATE` 行锁内写回新的 access/refresh 密文后继续执行；refresh 也失效则记 `token_expired`，鉴权服务不可达记 `auth_unavailable`。旧资源（无 refresh token）仍按 `token_expired` 处理。未来接入 API Key 只需替换该提供者。
- **Webhook 安全**：密钥 `whsec_` + `token_urlsafe(32)`，仅创建响应返回明文，落库为 SHA-256 哈希与前缀；触发端点用 `hmac.compare_digest` 常数时间比较，按 Webhook 统计最近 60 秒投递数限流（默认 60，`AGENT_WEBHOOK_RATE_LIMIT_PER_MINUTE`）；撤销为软删除，触发返回 404。
- **API**：`/api/scheduled-tasks`（CRUD + runs）、`/api/webhooks`（CRUD + deliveries + 公开触发 `POST /api/webhooks/<id>`）、`/api/batches`（创建/列表/详情）；完整请求响应见 [`api-reference.md`](api-reference.md)。

### 用户反馈闭环

- **写入**：`PUT /api/agents/<name>/chat/<sid>/messages/<mid>/feedback` 对当前用户自己会话中的 assistant 消息点赞/点踩（`rating: "up"|"down"`）并附可选 `comment`（trim 后最长 1000 字符，空存 `NULL`）；按 `(message_id, user_id)` upsert，DELETE 幂等撤回。跨用户、跨会话、跨 agent kind 或针对 user 消息统一 404。
- **读取**：聊天与简历共用的 `GET .../messages` 对每条 assistant 消息附带当前用户视角的 `feedback: {rating, comment} | null`；只按当前 `user_id` 查询，不泄露其他用户反馈，其他消息角色不增加该字段。
- **存储**：`message_feedback` 表（Alembic revision `a3b4c5d6e7f8`，基于 `a2b3c4d5e6f7`）：`id` 自增主键、`(message_id, user_id)` 唯一、`session_id` 与 `message_id` 外键均 `ON DELETE CASCADE`，索引 `(user_id, created_at)` 与 `(session_id)`；删除消息/会话时反馈同步清理。
- **评测导出**：`GET /api/admin/feedback/export?format=jsonl&rating=&from=&to=` 仅管理员可用。按 `(created_at, id)` 稳定升序输出 NDJSON，`input.messages` 只取被反馈 assistant 消息之前的 user/assistant 历史（截止到触发该回答的 user 消息，排除错误回答本身），错误回答文本放在 `metadata.bad_answer`；其余 metadata 含 `source=feedback`、`rating`、`comment`、`session_id`、`message_id`、`feedback_id`、`created_at`，schema 与评测回归 harness 对齐。`from`/`to` 为 ISO 8601 的 `[from, to)` 过滤，格式或参数非法返回 400。
- **回归用例页面**：`/feedback-regression` 消费上述导出结果，前端裁剪 `input.messages`、填写参考答案与确定性规则（`equals` / `contains` / `regex`），在本地验证「旧回答失败且参考答案通过」后下载带 `expected` 的 JSONL；旧回答/参考答案仅留在 metadata（`bad_answer` / `reference_answer` / `regression_rule`）。后端导出仍返回 `expected: null`，不持久化人工编辑后的用例。
- **前端**：`AgentChat.vue` 与简历页共用 `MessageBubble.vue` / `MessageFeedback.vue`：仅对持久化（有消息 id）且非流式的 assistant 消息显示 👍/👎；从历史 `feedback` 初始化，点击即 PUT（点踩展开备注输入），再次点击当前方向 DELETE，切换方向直接覆盖；成功后按消息 id 就地更新状态，失败只显示轻量错误。旧消息无 `feedback` 字段时按 `null` 处理。

## 9. 运维与部署

- 异步与主动执行 worker 内置在 `agent-runtime` 进程（lifespan 启停），不需要额外 compose 服务；
  多 worker 部署时靠 `FOR UPDATE SKIP LOCKED` 原子领取，`AGENT_SCHEDULER_ENABLED=false` 可只在指定实例关闭轮询。
- `kb-worker` 是独立 compose 服务（同 Agent Runtime 镜像，入口 `python -m agent_runtime.kb_worker`），不暴露端口；
  平台启动不依赖它，worker 挂掉时任务停留在 queued，恢复后继续领取。
- worker 启动时及每轮会回收超过 `AGENT_KB_JOB_STALE_SECONDS` 的 running 任务，标记失败并清理切块。
- 运维命令：`docker compose build agent-runtime kb-worker && docker compose up -d kb-worker`，
  日志看 `docker compose logs -f kb-worker`。

### 9.1 Docker Compose（推荐）

```bash
cd deploy
cp .env.example .env        # 至少填 JWT_SECRET；DEEPSEEK_API_KEY 可留空
docker compose up -d --build
docker compose ps           # 等 db/hub-server/tool-bridge/sandbox/agent-runtime 变 healthy
```

- 迁移由一次性服务 `migrate-hub-server` / `migrate-agent-runtime` 自动执行。
- `sandbox` 服务挂载 `/var/run/docker.sock`（高权限，只应在受信任宿主机部署），
  不发布宿主机端口；`agent-runtime` 通过 `http://sandbox:8000` 调用它，自身不挂 socket。
- 工作区工具默认关闭；关闭时 sandbox 不创建工作区容器，开启后按 `(user_id, workspace_id)`
  懒创建并复用。升级时先部署 sandbox，再部署 agent-runtime。
- 只改 agent 代码时：

```bash
cd deploy
docker compose build agent-runtime
docker compose up -d agent-runtime
docker compose logs -f agent-runtime
```

- 重启后保留数据：`db-data`（数据库）与 `agent-runtime-workspaces`（工作区）都是命名卷。
- 受限网络（代理/自签名 CA/私有 npm 源）构建 gateway 时，给 `docker build` 传
  `NODE_USE_ENV_PROXY=1`、`PROXY_CA_CERT_B64`、`NPM_REGISTRY`；普通环境不用。
  具体命令见 [`operations.md`](operations.md#docker-compose-部署)。

### 9.2 本地开发

```bash
# 依赖与数据库
uv sync
cd web-console && npm install && cd ..
cd deploy && docker compose up -d db && cd ..

# 迁移（Hub Server + Agent Runtime）
uv run alembic -c hub-server/hub_server/alembic.ini upgrade head
uv run alembic -c agent-runtime/agent_runtime/alembic.ini upgrade head

# agent 服务
set -a; source .env.local; set +a
uv run uvicorn agent_runtime.app:app --host 0.0.0.0 --port 8003 --workers 2 --access-log
```

### 9.3 迁移、清理与排障

```bash
# 迁移
uv run alembic -c agent-runtime/agent_runtime/alembic.ini upgrade head
uv run alembic -c agent-runtime/agent_runtime/alembic.ini heads

# 按保留天数清理过期数据与工作区孤儿；加 --dry-run 只报告不修改
AGENT_RUNTIME_DATABASE_URL='postgresql+asyncpg://agent_hub:agent_hub_dev@127.0.0.1:5432/agent_runtime' \
AGENT_RETENTION_DAYS=30 \
uv run python scripts/cleanup_agent_data.py --dry-run

# 健康检查（容器内）
docker compose exec -T agent-runtime python -c \
  "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/health').read())"
```

- 清理规则：**不删除仍存在于 `workspaces` 表中的工作区目录**（无论 mtime 多旧）；
  只删除已不存在工作区且超过保留期的孤儿目录 `<root>/<user>/workspaces/<id>`，以及超过
  保留期且数据库会话已不存在的旧按会话目录。数据库过期运行/事件/FileStore 文件仍由
  `purge_older_than` 处理。旧按会话目录不迁移，需要保留/立即清理时由运维手动处理。
- `GET /api/agents` 需要 Bearer 令牌；登录后可用于确认注册表与工具发现是否正常。
- 多 worker：运行互斥与事件顺序由数据库保证；FileStore 默认使用数据库实现。
- 超过 15 分钟的 `running` 运行会在下次 `RunStore.start` 时自动置为 `error`，
  避免进程崩溃后会话永久 409。
- 工作区工具默认关闭；启用时走 `sandbox` 工作区容器（无网络、只读根、非 root、仅挂当前
  工作区目录）。sandbox 挂载 Docker socket，属于高权限服务，启用前请完成隔离与安全验证。

## 10. 性能观测（本机实测）

> 以下数值是 LangGraph 迁移前的基线；迁移后新增 checkpointer、审批与压缩节点，
> 启动时间、镜像体积与推理链路的耗时需以最新压测为准。

| 指标 | 实测值 | 说明 |
|---|---|---|
| agent 镜像大小 | ~923 MB | litellm / fastmcp / tokenizers 等依赖 |
| `import agent_runtime.app` | ~0.7 s | litellm 惰性导入，不在启动路径 |
| 首次 `import litellm` | ~1.9 s | 第一次真实模型调用时发生 |
| 工具发现缓存 | 60 s | `AGENT_TOOL_CACHE_TTL`；按Tool Bridge origin 缓存 |
| 长任务超时 | 300 s | 与 nginx `proxy_read_timeout` 对齐；单次编排最多 32 次模型调用，长任务需关注 |

结论：健康检查 `start_period: 10s` 仍足够；镜像体积主要来自模型/ MCP 依赖，
若需瘦身可改用 `fastmcp-slim[client]` 或把模型网关拆成独立服务（后续优化）。
