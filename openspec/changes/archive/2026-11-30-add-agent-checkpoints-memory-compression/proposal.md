# Proposal

## Why

当前 agent 运行时是自研循环，只能向前追加：用户无法回到某轮对话之前，AI 生成的简历修改无法撤销，写操作没有执行前确认，长期会话会逼近模型上下文上限，用户偏好跨会话无法复用。业界主流做法是用 LangGraph 这类编排框架提供状态图、持久化 checkpointer、`interrupt()` 人机协同与 Store 记忆原语；继续在自研循环上补这些能力会把运行时、状态管理和 HITL 全部重写一遍。

现在把 agent 运行时迁移到 LangGraph，并在其原语上实现 checkpoint/回退、用户审批、memory 与上下文压缩，可以复用成熟的状态持久化与中断/恢复模型，减少自研状态机代码。

## What Changes

- **BREAKING**（运行时）：agent 执行从自研 `framework/agent.py` 循环迁移到 LangGraph `StateGraph`；使用 Postgres checkpointer 持久化 thread state，工具调用作为图节点，模型调用通过适配现有 LLM gateway 的 LangChain `BaseChatModel`。
- **BREAKING**（聊天 API 语义）：聊天响应统一为可恢复的 run 结果 `{run_id, session_id, status, reply?, approval?}`；需要审批时返回 `status=requires_approval` 而不是一直阻塞；决策接口用 `Command(resume=...)` 恢复图并返回同一结构。前端同步改造，不为旧响应形状保留兼容层。
- **Checkpoint 与回退**：产品级 checkpoint 映射到 LangGraph checkpoint；每次成功 run 自动记录、支持手动标记；回退会截断该点之后的消息/事件/运行/审批并恢复简历、资源绑定、模型覆盖、memory 与摘要状态。
- **用户审批**：按 agent + 工具配置策略；默认写操作与 `destructive` 工具需要审批；使用 LangGraph `interrupt()`/`Command(resume=...)`，支持批准、拒绝、超时与取消；待审批项持久化并可查询。
- **Memory 管理**：基于 LangGraph Store（用户命名空间）与结构化提炼，保存稳定偏好、事实与长期指令；每次成功 run 后异步提炼、去重、可启停/编辑/删除；新增管理页面；运行时按相关度与 token 预算注入。
- **上下文压缩（model-aware compaction）**：在模型调用前的图节点中按模型真实 `context_window` 计算预算，先清理旧工具结果，再用结构化累计摘要压缩较早对话，保留最近窗口原文；用真实 usage 校准；摘要持久化并随 checkpoint 回退；前端展示占用、摘要与手动压缩。
- **模型上下文窗口**：模型配置新增可选 `context_window`，供压缩预算使用。
- **直接替换**：不为旧运行时保留 feature flag 或兼容回退；同一 change 内删除自研 `framework/agent.py` 循环，chat/resume/general/planning/executor 全部改由 LangGraph 执行。测试仍覆盖行为基线，但不再保留 legacy 运行路径。
- 新增产品级 `agent_checkpoints`、`agent_approvals`、`agent_memory_settings` 表；memory 与 LangGraph checkpointer/store 使用各自持久化；`sessions` 增加 `langgraph_thread_id`；`model_configs` 增加 `context_window`。
- 前端新增：checkpoint 时间线与回退确认、工具审批卡片、Memory 管理页、上下文占用/摘要/手动压缩。

## Capabilities

### New Capabilities
- `agent-graph-runtime`: LangGraph StateGraph 执行、Postgres checkpointer、thread 与 session 映射、模型/工具节点适配、事件映射，以及自研循环的直接替换。
- `conversation-checkpoints`: 产品级 checkpoint 与 LangGraph checkpoint 的映射、自动/手动创建、回退（截断 + fork thread）与快照恢复范围。
- `tool-approval`: 按 agent + 工具的审批策略、`interrupt()` 暂停、决策恢复、超时/取消语义与前端交互。
- `agent-memory`: 用户级 memory 的提炼、去重、启停、编辑删除、管理页面、Store 命名空间与运行时注入预算。
- `context-compression`: 模型感知 token 预算、工具结果清理、结构化累计摘要、usage 校准、最近窗口与 checkpoint 联动。

### Modified Capabilities
- `agent-runtime`: 运行事件类型扩展；审批等待期间仍占用会话互斥；取消运行必须结束待审批项；运行时由 LangGraph 驱动但对外端点不变。
- `model-configuration`: 全局模型配置新增可选 `context_window`，用于压缩预算。

## Impact

- **后端**：`agent_runtime/framework/agent.py`、`orchestration.py`、`tools.py`、`persistence.py` 按 LangGraph 重构；`app.py` 适配 interrupt/resume 与新端点；`models.py`、Alembic 迁移；`hub_server/model_config*.py` 增加 `context_window`。
- **新增依赖**：`langgraph`、`langgraph-checkpoint-postgres`、`langchain-core`、`langmem`（memory 提炼；若不兼容则退回自研提炼 + Store）。
- **前端**：`AgentChat.vue`、`ChatView.vue`、`ResumeView.vue`、`useConversation.js`、`api/agent.js`、`api/memory.js`、`SettingsView.vue`、新增 `MemoryView.vue`；新增审批恢复流程、checkpoint 时间线、上下文占用与摘要。
- **接口**：聊天响应统一为 `{run_id, session_id, status, reply?, approval?}`；新增 approval resume、checkpoint、memory、context/compact 端点；不保留旧响应兼容。
- **数据**：新增产品级表与 `sessions.langgraph_thread_id`、`model_configs.context_window`；LangGraph checkpointer/store 使用库自带表；均为 additive，回退不会修改既有业务数据。
- **运维**：LangGraph checkpointer/store 表迁移方式与现有 Alembic 的关系需要明确（由库管理或脚本初始化）；多 worker 共享 Postgres 状态。
