# Proposal

## Why

AI 应用通常由系统自动创建检查点，用户不需要手动“打点”。当前对话页与简历页暴露「创建检查点」入口，且一轮运行只在结束时创建一个产品级 checkpoint；对于包含多次工具调用、上下文压缩或审批暂停的长轮次，用户无法回到轮内的关键步骤。参照 Cursor / Claude Code / Devin 等 agent 产品的常见做法，本次移除手动创建，并在轮内的主要执行边界自动创建可见、可回退的 checkpoint。

## What Changes

- **移除手动创建**：删除 `CheckpointPanel` 的标签输入框、「创建检查点」按钮、`creating` 状态与 `create` 事件；删除 `useConversation.createCheckpoint`、`checkpointCreating`、`createAgentCheckpoint` API；删除后端 `POST .../checkpoints`、`CreateCheckpointBody`、`app.state.create_manual_checkpoint` 与处理函数。**BREAKING**：手动创建接口移除。
- **新增轮内自动 checkpoint**：一轮运行内额外在以下时机创建自动 checkpoint：
  - 每次工具调用结束后（记录 `tool_result` 之后）
  - 上下文压缩执行前（确认本次将压缩时）
  - 审批中断前（运行暂停等待审批前）
- **保留轮末 checkpoint**：每次成功运行结束后仍自动创建一个轮末 checkpoint；失败、取消或被拒绝的 run 不创建。
- **审批结果回显**：批准/拒绝后追加一条 `tool` 角色的审批结果消息（工具名、决定、可选原因），在对话流中展示；刷新后仍可见，回退到审批前 checkpoint 时随该点之后的消息一起删除。
- **步骤时间线与回退**：工具与审批以动作步骤展示（「工具 · …」「审批 · … · 已批准/已拒绝」）；回退放进步骤的 `⋯` 菜单；检查点列表退到右侧历史抽屉，不再在对话里单独列检查点行。
- **阶段与可见性**：每个自动 checkpoint 记录阶段标识（`turn_end` / `tool_result` / `before_compression` / `before_approval`）和可读标签（如「工具 list_resumes」「审批 save_resume」「上下文压缩」「本轮结束」）。列表接口返回阶段；前端按消息位置把 checkpoint 内联到对话流（轮内挂在用户消息后、轮末挂在 assistant 消息后），不再放在对话顶部；审批卡片保持在暂停消息之后。
- **回退语义**：回退到轮内 checkpoint 时，删除该点之后的消息、事件、审批与后续 checkpoint，保留所属 run 记录作为审计，并从对应 LangGraph checkpoint fork 出新 thread；下一次运行使用新 thread 继续。运行中仍禁止回退（409）。
- **不改变**：自动 checkpoint 的快照范围、权限校验、LangGraph append-only 历史、简历/资源/摘要恢复逻辑；无数据库 schema 迁移（阶段写入现有 `state` JSON）。
- 更新前端/后端测试、`docs/api-reference.md`、`docs/agent-framework.md` 与 `conversation-checkpoints` 规范。

## Capabilities

### New Capabilities

（无。）

### Modified Capabilities

- `conversation-checkpoints`: 移除手动创建要求；新增轮内自动 checkpoint（工具后、压缩前、审批前）与阶段标识；列表返回阶段；轮内 checkpoint 可回退并补充回退语义。

## Impact

- 前端：`web-console/src/components/CheckpointPanel.vue`、`components/AgentChat.vue`、`views/ResumeView.vue`、`composables/useConversation.js`、`api/agent.js`。
- 后端：`agent-runtime/agent_runtime/app.py`（运行收尾、事件 sink、压缩钩子、审批中断）、`checkpoints/api.py`、`checkpoints/store.py`（阶段写入/读取）。
- 测试：`tests/test_agent_langgraph_integration.py`、新增轮内 checkpoint 与阶段/回退测试；`web-console` 的 CheckpointPanel/useConversation 测试。
- 文档：`docs/api-reference.md`、`docs/agent-framework.md`。
- 无数据库 schema 变更；历史 `kind=manual` 数据保留可读可回退。
