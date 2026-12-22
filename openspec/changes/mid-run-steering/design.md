# Design

## Context

现有 `framework/agent.py` 的 LangGraph 在 `model_node` 调模型、`execute_tools` 执行单个或并行批次工具；`RunStore.start` 保证会话级 running 互斥。前端 `AgentChat.vue` 在 `busy` 时禁用 textarea；`useConversation` 消费 SSE 的 `meta/delta/tool_status/usage/approval/done/error` 事件。运行事件经 `EventStore` 落入 `agent_events`。

## Goals / Non-Goals

**Goals:**
- 以独立 steering 存储与 API 接收运行中补充要求，不破坏 `session_busy` 互斥。
- 在图节点边界原子消费补充要求，丢弃未启动工具调用并持久化生效步骤。
- 刷新后通过事件/查询恢复补充要求状态与时间线标记。

**Non-Goals:**
- 不支持多 Agent 编排中的 steering。
- 不撤销已执行工具、不中断正在执行的单次工具/并行批次。
- 不把补充要求当作新运行或新会话消息落库为普通 user message。

## Decisions

- **存储模型**：新增 `agent_stearings` 表：`id`、`run_id`、`session_id`、`content`、`status`（`pending`/`applied`/`withdrawn`/`unapplied`）、`applied_step`、`created_at`、`applied_at`、`withdrawn_at`。API 仅允许向当前 `running` run 提交；消费用带 `WHERE status='pending'` 的条件更新保证撤回与生效竞态下只有一个成功。
- **API**：`POST /api/agents/{agent_name}/chat/{session_id}/runs/{run_id}/steering` 与 `DELETE .../steering/{steering_id}`，以及按会话/运行查询接口。普通聊天/stream 端点仍受 `session_busy` 约束。
- **消费边界**：通过 `ctx.extra["steering_hook"]` 注入异步回调；`model_node` 在调用模型前消费，`execute_tools` 在处理 `pending_tool_calls` 前（并行批次开始前）消费。消费返回待生效内容后，节点在状态消息中追加一条带明确标识的补充要求消息（不伪装成用户原始消息），并清空 `pending_tool_calls`；模型随后基于既有 messages（含已执行工具结果）重新规划。已执行工具事件与消息保留。
- **步骤编号**：图状态维护单调 step 计数（每次模型调用/工具批次推进），消费时记录当前 step 为 `applied_step`；事件 `steering_applied` 携带 `step`。步骤定义统一为「模型调用 + 其触发的工具批次」为一轮。
- **事件**：扩展事件类型 `steering_submitted`、`steering_applied`、`steering_withdrawn`、`steering_unapplied`（含 `steering_id`、`content`、可选 `step`），落 `agent_events` 并支持 SSE 转发。运行结束时把仍为 `pending` 的记录条件更新为 `unapplied` 并写事件。
- **前端**：`useConversation` 从 `meta` 保存 `run_id`；`sending` 时输入框不再 disabled，提交调用 steering API 并显示待生效条与撤回；监听 steering 事件/加载会话时拉取 steering 列表，在时间线渲染标记与未应用操作。撤回/生效状态以服务端返回为准。

## Risks / Trade-offs

- 撤回与生效竞态 → 数据库条件更新，只有一个状态变更成功，另一请求返回明确结果。
- 并行批次中途无法打断 → 明确在批次结束后生效，测试覆盖该边界。
- 刷新恢复依赖事件/查询 → 提供按会话查询 steering 的接口，前端加载会话时一并读取。
- 审批暂停期间提交 → steering 在恢复后的下一个节点边界消费；运行结束未消费则标为未应用。
- 图状态持久化形状变化 → 新增 step 计数与 steering 标记字段带默认值，不改既有 checkpoint 读写。
