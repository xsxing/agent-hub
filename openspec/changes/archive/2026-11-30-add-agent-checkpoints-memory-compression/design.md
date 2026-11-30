# Design

## Context

当前运行时是自研循环（见 proposal.md 的动机）：

- `framework/agent.py` 负责 system prompt + 历史 + 工具循环；`framework/orchestration.py` 负责 planning/executor、delegate、handoff。
- `messages`、`agent_runs`、`agent_events` 已经持久化；单会话互斥由数据库部分唯一索引保证。
- 工具执行集中在 `ResolvedTools.execute`；LLM 通过 `LLMGateway`，错误分类为 auth/network/api。
- 简历正文在 Hub Server；agent-runtime 通过 Tool Bridge 调用简历工具。
- 前端所有对话页共用 `useConversation` 与 `AgentChat`。
- PostgreSQL 已启用 pgvector；模型配置目前没有上下文窗口字段。

本次把执行层直接替换为 LangGraph，并基于其 checkpointer、`interrupt()` 与 Store 实现三个功能。约束：不保留旧运行时/旧响应兼容；前端、API 与表结构随本次一起调整；多 worker 必须共享状态。

## Goals / Non-Goals

**Goals:**

- 用 LangGraph `StateGraph` 统一 chat/resume/general/planning/executor 的执行、暂停、恢复与状态持久化。
- 产品级 checkpoint/回退、审批、memory、结构化压缩建立在 LangGraph 原语之上。
- 保留现有事件溯源、工具语义、MCP/Tool Bridge、工作区与错误映射。
- 直接删除自研循环，只保留 LangGraph 执行路径；测试覆盖行为基线，但不保留运行时回退。

**Non-Goals:**

- 不做分支式对话 UI；回退通过 fork 新 thread 实现线性继续。
- 不支持审批时编辑工具参数（只有批准/拒绝）。
- 不回退工作区容器内的文件与进程状态。
- 不做跨用户共享 memory。
- 不改变 MCP 协议与 Tool Bridge 转发语义。

## Decisions

### D1：LangGraph 运行时基础与直接替换

- 每个 agent 构建一个 `StateGraph`；共享状态 schema：
  - `messages`（LangChain `AnyMessage` 列表，`add_messages` reducer）
  - `summary`（结构化摘要 dict）、`summary_version`
  - `memory`（注入的 memory 条目）、`memory_context_tokens`
  - `cancel_requested`、`run_id`、`session_id`、`agent`
  - `last_prompt_tokens`、`context_tokens`、`approval`（当前审批信息）
- 图节点：`prepare_context`（memory 检索 + 压缩 + system prompt）→ `model` → 条件分支 `tools` / `finish`；`tools` 节点内做审批 `interrupt()`；planning/executor 用子图或专用节点表达 delegate/handoff。
- 模型节点使用自定义 `BaseChatModel` 适配器包装现有 `LLMGateway.chat`，保留 auth/network/api 错误分类；不直接把 litellm/OpenAI SDK 暴露给图。
- 工具节点使用自定义 `execute_tools` 节点（不直接依赖 `ToolNode`），逐个调用 `ResolvedTools.execute`，保留 `Observation`、allow/deny、破坏性过滤、MCP/工作区语义。
- 事件仍写入现有 `agent_events`：节点/工具显式调用 `EventStore.append`，不依赖 LangGraph 的 streaming 事件格式。
- 本次变更内删除自研 `framework/agent.py` 循环；不保留 `AGENT_RUNTIME_IMPL` 或 legacy 分支。行为基线通过测试覆盖，发布回滚依赖部署回滚（上一版本镜像/提交），而不是运行时开关。
- 备选：继续自研循环（否决——用户选择 LangGraph，且状态机/HITL/checkpointer 需要重复实现）；保留 legacy 双路径（否决——用户明确要求不承担兼容维护成本）。

### D2：Thread、Session 与 Checkpoint 映射

- `sessions` 增加 `langgraph_thread_id`（nullable）；会话首次运行或回退 fork 后写入。
- 每次运行使用 `thread_id=langgraph_thread_id`；一次会话内多个 run 共用 thread，LangGraph checkpointer 记录每个 super-step。
- 产品级 `agent_checkpoints` 保存业务可用的 checkpoint：
  - `langgraph_thread_id`、`langgraph_checkpoint_id`；
  - `message_id` / `event_id` 游标；
  - `state` JSONB：简历快照、技能/知识库 id、模型覆盖、摘要版本、本会话 memory 引用。
- 自动 checkpoint 在一次 run 正常结束后创建，读取 `graph.aget_state()` 的 checkpoint id；手动 checkpoint 同样记录当前最新 checkpoint。
- 回退：
  1. 校验会话无 running run；
  2. 通过 Tool Bridge 恢复简历快照；
  3. 在一个数据库事务中删除游标之后的消息、事件、runs、approvals、checkpoints；
  4. 从目标 LangGraph checkpoint 读取 state，写入一个**新的 thread_id**（fork），更新 `sessions.langgraph_thread_id`；
  5. 恢复资源/模型/摘要/memory 状态，追加回退提示消息；
  6. 旧 thread 保留作为审计，不再作为活动状态。
- 不直接删除 LangGraph checkpointer 的 append-only 表；fork 是官方支持的继续方式，也避免破坏内部状态。
- LangGraph checkpointer 表由 `AsyncPostgresSaver.setup()` 在部署迁移步骤中初始化（幂等），与业务 Alembic 分开；业务表仍由 Alembic 管理。

备选：直接删除 LangGraph checkpoint 行（否决——内部表结构不稳定）；回退后沿用旧 thread 继续（否决——会在历史中留下被用户回退的 checkpoint，UI 语义混乱）。

### D3：审批 = interrupt + Command(resume)

- `AgentSpec` 增加 `approval: ApprovalPolicy(mode="destructive"|"all"|"none", tools=frozenset())`；默认 `destructive`。
- `execute_tools` 节点在工具执行前判断策略；需要审批时调用 `interrupt({"approval_id", "tool", "arguments_summary", "run_id"})`，图暂停并返回 Interrupt。
- 聊天端点检测到 Interrupt：
  - 持久化 `agent_approvals(pending)` 与 `approval_requested` 事件；
  - 返回 `200 {"run_id", "session_id", "status": "requires_approval", "approval": {...}}`，而不是等待。
- 决策端点：
  - 校验归属与状态（只有 pending 可决策）；
  - 更新 `agent_approvals` 与 `approval_resolved` 事件；
  - 调用 `graph.ainvoke(Command(resume={"decision": "...", "reason": "..."}), config={thread_id})`；
  - 返回同一结构：`status=completed` + `reply`，或下一次 `status=requires_approval` + `approval`。
- 超时：后台清理任务用 `UPDATE ... WHERE status='pending' AND requested_at < now() - timeout RETURNING` 抢占，置 `expired` 并以拒绝恢复图；多 worker 只有一个任务能 claim。
- 取消：取消端点设置 `agent_runs.cancel_requested`，把所有 pending approval 置 `cancelled`；若图处于 interrupt，调用 `Command(resume={"decision": "cancel"})` 让其终止；节点每步仍查数据库取消标记。
- 决策幂等：approval 状态只允许前进一步；重复请求返回当前状态，不重复执行工具。
- 参数落库但不写日志；前端只展示工具名与参数摘要。

备选：请求内轮询等待审批（否决——LangGraph interrupt 的标准用法是返回并由客户端恢复，轮询会占用请求与连接）；进程内 Event（否决——多 worker 无法唤醒）。

### D4：Memory = LangGraph Store + 提炼

- 使用 LangGraph `AsyncPostgresStore`（pgvector 索引）保存 memory：
  - namespace `(str(user_id), "memories")`；
  - item value：`{kind, content, confidence, source_session_id, source_run_id, status, created_at, updated_at}`。
- 提炼：使用 LangMem 的 memory manager（若与当前 LangGraph 版本兼容）或等价的自研提炼器；每次成功 run 后后台异步执行，输入最近 10 条消息与已有相似 memory，输出 0-3 条，规范化去重后写入 Store。
- 管理 API 包装 Store：list/search/put/delete；按 namespace 隔离用户；编辑/停用/删除直接操作 Store item。
- 用户总开关存 `agent_memory_settings` 小表（Store 不适合存单例设置）；关闭后不提炼、不注入。
- 注入：`prepare_context` 节点检索 store（有 embedding 时向量检索，否则按更新时间），按 token 预算格式化到 system prompt 的 `[用户长期记忆]` 区块。
- 来源会话删除时 memory 保留，`source_session_id` 作为弱引用；管理页显示可读来源。

备选：自研 memory 表（否决——既然迁移 LangGraph，使用 Store 可复用向量索引与命名空间）；每轮提炼（否决——成本与噪声）。

### D5：上下文压缩 = graph 内 model-aware compaction

- 在 `prepare_context` 节点执行，每次模型调用前都会运行：
  1. 从生效模型配置读取 `context_window`；未配置时按供应商预设兜底（DeepSeek/GLM），仍未知用保守默认值；
  2. 预算 = `context_window - 输出预留 - 工具定义预留`，默认在 80% 触发；
  3. 用 `litellm.token_counter`（失败时字符启发式）估算；
  4. 先清理旧 tool 结果：较早的 ToolMessage 替换为 `[已清理: 工具名, 结果摘要]`，保留最近 K 条与单条上限；
  5. 仍超阈值时生成结构化累计摘要（字段：目标、约束/偏好、决定、已完成动作、产物引用、未决问题、下一步），保留最近窗口原文；
  6. 更新 state 的 `summary`、`messages`、`context_tokens`，镜像写入 `session_summaries`（active 版本），发出 `context_compressed` 事件。
- 用模型响应的 `usage.prompt_tokens` 更新 `last_prompt_tokens`，校准后续估算；压缩后目标降到阈值的 60% 以下，避免抖动。
- 失败降级：摘要失败时只做工具清理 + 最近窗口截断，写 `context_compressed(degraded=true)`，不返回 5xx。
- checkpoint 保存 `summary_version`；回退 fork 时从目标 state 恢复摘要并删除之后的 `session_summaries` 版本。
- 前端：`GET .../context` 返回占用、阈值、摘要；`POST .../compact` 手动触发；聊天页展示占用条与可折叠摘要。

备选：固定 24k 阈值（否决——不 model-aware）；自由文本摘要（否决——容易丢约束）；把摘要写回 messages 表（否决——污染用户可见历史）。

### D6：API 与聊天响应

- 聊天端点保持路径，但响应统一为 run 结果：
  - 完成：`{run_id, session_id, status: "completed", reply, suggested_actions?}`；
  - 需要审批：`{run_id, session_id, status: "requires_approval", approval: {id, tool, arguments_summary, expires_at}}`。
- `POST /api/agents/{agent}/chat/{sid}/approvals/{approval_id}`：`{decision: "approve"|"reject", reason?}` → 恢复图，返回最终回复或下一次审批。
- Checkpoint：`GET/POST .../checkpoints`、`POST .../checkpoints/{id}/restore`。
- Memory：`GET/POST /api/memories`、`PATCH/DELETE /api/memories/{id}`、`GET/PATCH /api/memories/settings`。
- Context：`GET .../context`、`POST .../compact`。
- 所有端点沿用 `service-runtime` 错误契约；越权 404；运行中回退 409 `session_busy`。

### D7：前端交互

- `useConversation.send` 改为处理统一 run 结果：`status=completed` 写入 assistant 消息；`status=requires_approval` 保留用户消息、展示审批卡片、不写 assistant 消息；决策后按同一结构写入回复或继续展示下一次审批。
- `AgentChat` 增加审批卡片、checkpoint 时间线与回退二次确认、上下文占用条与摘要卡片。
- 新增 `MemoryView`（`/memories`）与导航；`SettingsView` 增加 `context_window` 输入。
- 页面刷新后通过 `GET .../approvals?status=pending` 恢复待审批卡片。

### D8：数据与依赖

- 业务 Alembic：
  - `agent_checkpoints`、`agent_approvals`、`agent_memory_settings`；
  - `sessions.langgraph_thread_id`；
  - `model_configs.context_window`。
- LangGraph 自有表：checkpointer 与 store 由库的 `setup()` 初始化（幂等），在迁移服务中执行；不与业务 Alembic 混用。
- 新依赖：`langgraph`、`langgraph-checkpoint-postgres`、`langchain-core`、`langmem`；`langgraph-checkpoint-postgres` 依赖 psycopg 3，需要把 `psycopg[binary]` 加回运行时依赖（与 asyncpg 并存：asyncpg 用于业务 ORM，psycopg 用于 LangGraph 持久化）。
- 版本锁定在迁移前通过 spike 验证与现有 FastAPI/MCP/asyncpg 共存。

### D9：安全与归属

- 所有新端点先校验会话/条目属于当前用户；越权 404。
- 审批参数、memory 内容、摘要不写含令牌的日志；事件与响应不回传凭据。
- 回退需要显式 `confirm=true` 与前端二次确认。
- Memory 按用户 namespace 隔离；管理 API 不接受任意 namespace。

### D10：实施与回滚顺序

1. 依赖 spike（LangGraph + Postgres saver/store + psycopg），验证 checkpointer、interrupt、Store 与 asyncpg 业务库共存。
2. 删除自研循环，迁移 chat/resume/general 到 LangGraph；同步改前端统一 run 响应。
3. 迁移 planning/executor/delegate/handoff 子图。
4. 上线 checkpoint/回退、审批、memory、压缩。
5. 全量回归与前端构建；一次性发布后端 + 前端。
6. 回滚依赖部署回滚（上一版本镜像/提交）与 Alembic downgrade；不提供运行时 legacy 开关。

## Risks / Trade-offs

- [LangGraph 版本与 FastAPI/asyncpg/MCP 共存] → 先做 spike，锁版本；psycopg 仅用于 LangGraph 持久化。
- [checkpointer/store 表生命周期与 Alembic 分离] → 部署迁移服务显式调用 `setup()`，文档化；升级 LangGraph 时单独验证表结构。
- [图状态与业务事件/消息双写不一致] → 以图执行为源、事件/消息在节点内同步写入；回归测试覆盖事件顺序。
- [无兼容层导致发布风险集中] → 后端与前端同版本发布；发布前跑全量回归与浏览器验收；回滚靠上一版本镜像与数据库 downgrade。
- [超时清理与多 worker 重复恢复] → 用条件 UPDATE 抢占，只有赢家恢复。
- [回退 fork 产生大量旧 thread] → 旧 thread 仅审计；提供按保留期清理任务（后续可加）。
- [压缩摘要质量与 token 估算偏差] → 结构化 schema + usage 校准 + 降级截断；阈值留余量。
- [Memory 隐私与成本] → 用户总开关、管理页可删除；提炼异步、失败静默、注入有预算。
- [LangMem 兼容性] → 提炼器设计为可替换；LangMem 不兼容时退回自研提炼 + Store。
- [编排子图审批恢复] → 恢复子/主 agent 后，读取父 agent checkpoint，把子结果作为
  `ToolMessage` 注入，并用新的编排 thread 重新进入完整 orchestration 工作流；
  父 agent 可以继续 delegate/handoff，多次审批会递归暂停/恢复。编排调度图本身仍是无状态调度器，
  恢复点是父 agent 的 checkpoint。
- [审批令牌托管] → 超时恢复需要用户令牌；用 Fernet 加密存 `agent_approvals`，决策/超时后清除，
  未配置密钥时退化为“超时结束运行并提示”。

## Migration Plan

- 阶段 0：依赖 spike，验证 LangGraph checkpointer/interrupt/Store 与 asyncpg 业务库共存。
- 阶段 1：删除自研循环，LangGraph 接管 chat/resume/general；前端切统一 run 响应。
- 阶段 2：planning/executor/delegate/handoff 子图。
- 阶段 3：checkpoint/回退、审批、memory、压缩。
- 阶段 4：全量回归、前端构建、一次性发布。
- 数据回滚：业务表 downgrade 删除新增列/表；LangGraph 自有表可保留（不影响业务）或按库文档清理。

## Open Questions

- LangMem 的 memory manager 与当前 LangGraph/LangChain 版本是否兼容：spike 中验证，不兼容则用自研提炼器写 Store。
- 审批超时后的后台恢复由哪个进程执行：先由每个 app 进程的清理任务用 DB 抢占，后续可拆独立 sweeper。
- `context_window` 是否还需要从供应商 `/models` 自动探测：先手工/预设配置，后续再加。
