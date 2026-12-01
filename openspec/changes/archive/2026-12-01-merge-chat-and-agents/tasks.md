# Tasks

## 1. 前端合并

- [x] 1.1 `router.js`:`/` 与 `/chat` 重定向到 `/agents/chat`,登录/权限回退同步;删除 ChatView 路由。
- [x] 1.2 `App.vue`:导航改为「对话 / 简历工作台 / 技能 / 知识库」。
- [x] 1.3 `AgentView.vue`:标题改「对话」,保留 agent 选择、工作区侧栏与文件抽屉;向 AgentChat 传当前会话标题。
- [x] 1.4 `AgentChat.vue`:保留 agent 选择与会话标题;移植 `/` 技能命令、空状态与输入卡片样式;删除 `ChatView.vue`。
- [x] 1.5 `useWorkspaceShell.js`:chat 会话路由改为 `/agents/chat`,resume 仍为 `/resume`。

## 2. 规格、文档与验证

- [x] 2.1 更新 `workspace-console` 规格、README、`docs/agent-framework.md`、`web-console/README.md` 的页面/导航描述。
- [x] 2.2 前端 `npm run build` 通过;浏览器验证 `/chat` 重定向、统一对话页、历史会话打开。
- [x] 2.3 浏览器验证 `/resume` 仍可创建文件(`resume_test.md`),工作区文件可下载。
- [x] 2.4 归档该 OpenSpec change 并同步规格。

## Workflow follow-up

- Commit and push are handled separately after review.
