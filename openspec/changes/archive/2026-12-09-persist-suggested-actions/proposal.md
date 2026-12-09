# Proposal

## Why

建议动作（话题推荐 / 简历后续动作）目前只在 `done` 响应里返回并保存在前端内存中；刷新页面或切换会话后按钮消失，用户失去刚看到的可点击追问。每轮技能标识已经按消息持久化，建议动作也应随 assistant 消息保存，刷新历史后恢复。

## What Changes

- **持久化建议动作**：assistant 消息保存该轮生成的 `suggested_actions`（数组，可为空）；生成规则、形状与实时响应保持不变。
- **历史接口返回**：消息历史接口返回每条消息的 `suggested_actions`；旧消息为 `null`/缺失。
- **前端恢复**：打开会话、切换会话或回退 checkpoint 后，从最近一条 assistant 消息恢复建议动作按钮；最近一条不是 assistant 消息时不显示；新发送后清空。
- **覆盖普通对话与简历**：两者共用同一套 assistant 消息持久化与恢复逻辑；生成时机（普通对话 AI 推荐 / 简历规则推荐）不变。
- 测试：持久化字段、历史接口、实时响应、刷新/切换/checkpoint 恢复、旧消息无按钮、malformed 形状防御。

## Capabilities

### New Capabilities

- `suggested-action-history`: assistant 消息建议动作的持久化、历史返回与前端恢复。

### Modified Capabilities

- `agent-runtime`: 消息历史接口返回 assistant 消息的 `suggested_actions`；completed 运行的持久化结果与实时响应一致。

## Impact

- 后端：`agent_runtime/models.py`（`Message` 新增 `suggested_actions` JSONB）、`history.py`（`append_message` 接收并在 `list_messages` 返回）、`app.py`（assistant 消息写入与 payload 复用同一份建议动作）、Alembic 迁移。
- 前端：`web-console/src/composables/useConversation.js`（mapHistory / restore / applyRunResult）、相关测试。
- 数据：`messages` 表新增可空 JSONB；旧消息不回填。
- 兼容性：实时响应形状不变；旧消息没有建议动作时不显示按钮；不增加历史加载时的模型调用。
