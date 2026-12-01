# Proposal

## Why

`/chat`（固定 chat agent）与 `/agents`（可切换 chat/general/planner/executor 的 AgentView）功能高度重叠；用户希望合并为一个统一对话入口，同时保留独立的简历工作台。简历 agent 也需要与聊天一致的工作区文件能力。

## What Changes

- 统一对话页保留 `/agents/chat`（AgentView + AgentChat）；`/chat` 重定向到 `/agents/chat`。
- 顶栏只保留「对话 / 简历工作台 / 技能 / 知识库」；助手与聊天入口合并为「对话」。
- 合并时保留 agent 选择、工作区侧栏/文件抽屉、会话标题、`/` 技能触发、审批、检查点与上下文面板。
- 删除独立 `ChatView.vue`;`/chat` 旧地址兼容重定向。
- 简历工作台保持独立；`resume` agent 已启用工作区工具,可创建/下载文件。
- 更新 `workspace-console` 规格、README、`docs/agent-framework.md` 与前端 README。

## Capabilities

### New Capabilities

（无。）

### Modified Capabilities

- `workspace-console`: 工作区侧栏的承载页面从 `/chat`、`/resume`、`/agents` 调整为统一对话页 `/agents/chat` 与 `/resume`;`/chat` 重定向。

## Impact

- 前端 `web-console`: `router.js`、`App.vue`、`AgentView.vue`、`AgentChat.vue`、删除 `ChatView.vue`、`useWorkspaceShell.js`、登录/设置/用户页重定向、文档。
- 规格: `workspace-console`。
- 后端/数据/API: 无变化;`resume` 工作区工具在此前变更已启用。
