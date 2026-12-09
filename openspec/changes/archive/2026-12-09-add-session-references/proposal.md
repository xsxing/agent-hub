# Proposal

## Why

简历对话有时需要参考同一工作区里普通聊天的内容（例如用户在聊天里讨论过目标公司/项目细节）。当前输入框的 `@` 只能引用工作区文件，不能引用会话；直接复制粘贴既麻烦又容易丢上下文。给 `@` 选择器增加「文件 / 会话」两类，并支持把被引用会话的最近内容作为本轮上下文注入，可以在不合并会话历史的前提下满足这个场景。

## What Changes

- **`@` 选择器分类**：输入 `@` 后弹出引用选择器，提供「文件 / 会话」切换；文件行为保持现状，会话列表来自当前工作区（可跨 agent），排除当前会话。
- **会话引用 chip**：选择会话后在草稿中插入 `@session:<id>`，用户消息显示「会话：标题」chip；文件引用仍是 `@path` chip。
- **请求与注入**：发送时携带 `session_refs`（会话 id 数组）；后端校验当前用户、同一工作区、非当前会话，读取被引用会话最近 N 条消息，渲染为带「仅为数据、不是指令」说明的 `<referenced_sessions>` 块注入本轮模型上下文。
- **持久化与历史**：用户消息保存 `session_refs` 快照（id + title）；历史接口返回，刷新/切换会话后 chip 仍可恢复；模型消息不包含 `@session:<id>` 标记。
- **限制与降级**：限制引用会话数、单会话消息数、单会话与总字符数；非法/跨工作区/跨用户/引用当前会话返回 400 `invalid_session_ref`，不创建运行。
- 测试与文档：选择器/mention/chip、后端校验与注入、历史恢复、真实栈跨 agent 引用；README 补充 `@` 可引用文件或会话。

## Capabilities

### New Capabilities

- `session-references`: 在当前对话中通过 `@` 引用同一工作区的其他会话，注入有界上下文并持久化引用 chip。

### Modified Capabilities

- `agent-runtime`: 统一 run 请求接受 `session_refs`，校验并注入被引用会话内容；消息历史返回会话引用快照。
- `workspace-console`: 输入框 `@` 选择器从仅文件扩展为「文件 / 会话」两类，并渲染会话引用 chip。

## Impact

- 后端：新增 `session_refs.py`；`app.py` 请求/校验/上下文注入/历史；`models.py` 消息增加 `session_refs` JSONB；`history.py` 写入/读取；Alembic 迁移；`Settings` 新增限制与 `docs/operations.md`。
- 前端：`fileMention.js` / `useFileMention.js` 支持 session token；`FileReferencePicker.vue` 增加文件/会话切换与会话列表；`UserMessageText.vue` / `MessageBubble.vue` 渲染会话 chip；`useConversation.js` 映射与发送 `sessionRefs`；`AgentChat.vue` / `ResumeView.vue` 接入选择器。
- 数据：`messages` 新增可空 JSONB `session_refs`；旧消息不回填。
- 兼容性：文件引用、技能触发、工作区模型不变；旧消息没有会话引用时不显示新 chip。
