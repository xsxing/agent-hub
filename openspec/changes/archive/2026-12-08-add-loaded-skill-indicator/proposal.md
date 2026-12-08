# Proposal

## Why

聊天页和简历页绑定技能后，界面只显示 `技能 (1)`，用户看不出到底加载了哪个技能；`/skill-name` 在发送时还会被剥离，消息气泡里也看不到技能名。与 Claude Code 那种一眼可见的技能加载提示相比，当前技能特性不够明确。

## What Changes

- 在聊天与简历页的对话区域增加「已加载技能」指示条，显示技能标题和 `/skill-name`，例如「已加载技能：后端面试官 `/backend-interviewer`」。
- 指示条随技能选择实时更新；重新打开会话时从会话资源恢复；没有绑定技能时不渲染。
- 技能指示条不阻塞输入、消息渲染或现有技能选择面板。
- 补充组件测试、聊天/简历集成验证，并更新 README 效果图与说明。

## Capabilities

### New Capabilities

（无。）

### Modified Capabilities

- `conversational-skills`: 增加已加载技能在聊天/简历页的可见标识要求。

## Impact

- 前端：新增 `LoadedSkills.vue`、`AgentChat.vue`、`ResumeView.vue`、组件测试。
- 文档：`README.md` 与 `docs/images/app-chat.png`。
- 无后端/数据库变更。
