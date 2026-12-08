# Proposal

## Why

当前 `/skill-name` 只在发送前被剥离并绑定为 `skill_ids`，用户消息气泡与历史记录里看不到这次技能调用；用户界面上只剩顶部的「已加载技能」提示，无法直观看出“这条消息是用 `/backend-interviewer` 发出的”。这与用户对斜杠调用的预期不一致，也不利于会话回看时理解上下文。

## What Changes

- 聊天页与简历页发送 `/skill-name` 时，除 `message`（剥离命令后的模型输入）外，请求新增可选的 `display_message`（保留 `/skill-name` 的原始输入）。
- 后端用 `display_message` 持久化用户消息并返回历史；模型上下文仍使用剥离后的 `message`，不把斜杠命令当作普通指令。
- 用户消息气泡把开头的 `/skill-name` 渲染为技能调用 chip；历史恢复后仍可见。
- 未使用 `/` 调用或未提供 `display_message` 时，行为与原来完全一致。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `conversational-skills`: 增加技能调用在用户消息中的可见展示与持久化要求；原有“发送时剥离前缀、携带 `skill_ids`”行为保持不变。

## Impact

- `agent-runtime/agent_runtime/app.py`：`ChatBody.display_message`，用户消息落库展示。
- `web-console/src/api/agent.js`、`AgentChat.vue`、`ResumeView.vue`、`useConversation.js`、`UserMessageText.vue`、`MessageBubble.vue`。
- REST：`POST /api/agents/<name>/chat` 与 `chat/stream` 新增可选 `display_message`；`GET .../messages` 返回展示文本。
- 文档：README 截图/说明、`docs/api-reference.md`。
