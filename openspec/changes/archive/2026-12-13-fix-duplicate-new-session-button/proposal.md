# Proposal

## Why

工作区侧栏在当前 agent 没有会话时，会同时显示会话列表上方的常驻「+ 新建会话」和空状态里的「新建会话」两个按钮；两者绑定同一个 `onNewSession`，功能完全重复，容易让用户误以为是不同操作。另外，当 URL 已经处于无 `session` 的新会话状态时，点击该入口只同步 URL（无变化），输入框草稿与粘贴附件不会被清空，用户会感觉按钮没有反应。

## What Changes

- 删除空状态 `.ws-empty` 内的「新建会话」按钮，保留会话列表上方常驻的「+ 新建会话」入口。
- 空状态文案改为提示用户使用上方入口（例如“当前 agent 还没有会话，点击上方「+ 新建会话」开始”）。
- 点击常驻入口时显式清空当前对话、输入框草稿、粘贴附件与草稿 session id，并让输入框获得焦点；即使 URL 已经没有 `session` 也必须生效。
- 新建会话时丢弃在途粘贴上传结果，避免附件落到重置后的草稿。
- 更新侧栏、对话页、简历页与粘贴附件测试，覆盖上述行为。
- 首次发送仍按原有 `draft_session_id` 流程创建会话。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `workspace-console`: 新增“空状态不重复新建入口”requirement，明确空状态与常驻新建入口的关系。

## Impact

- 前端：`WorkspaceSidebar.vue`、`AgentChat.vue`、`AgentView.vue`、`ResumeView.vue`、`usePasteAttachment.js` 与对应测试；普通对话页与简历页共用该侧栏。
- 后端、接口、数据库：无变化。
- 行为：去掉重复视觉入口；点击入口始终重置本地草稿，首次发送仍按 `draft_session_id` 懒创建会话。
