# Design

## Context

- `/chat` 是固定的 chat agent 页面(含工作区侧栏、技能/知识库、检查点、`/` 技能命令、会话标题与输入卡片)。
- `/agents/:name?` 的 AgentView + AgentChat 已具备 agent 选择、工作区侧栏/文件抽屉、会话列表、审批、检查点与上下文面板;能力与 `/chat` 高度重叠。
- `/resume` 是独立工作台,含简历列表/预览和工作区文件抽屉;resume agent 已启用 `workspace_tools`。

## Goals / Non-Goals

**Goals:**

- 一个统一对话入口,保留 agent 选择与 chat 页的核心交互。
- `/chat` 旧链接兼容重定向;历史会话仍可从工作区侧栏打开。
- 简历工作台保持独立,并继续具备工作区文件能力。

**Non-Goals:**

- 不把简历列表/预览合并进对话页。
- 不改后端 API/数据模型或工作区工具安全参数。

## Decisions

### D1 保留 AgentView/AgentChat 作为统一对话页

- 路由 `/agents/chat` 作为入口;`/chat`、`/`、登录/权限回退都指向 `/agents/chat`。
- AgentChat 增加 `sessionTitle` 覆盖、`/` 技能命令、空状态与输入卡片样式,与 ChatView 的能力对齐。
- 删除 ChatView,避免双入口与死代码。

### D2 导航与重定向

- 顶栏只保留「对话 / 简历工作台 / 技能 / 知识库」;「对话」指向 `/agents/chat`。
- `useWorkspaceShell.sessionRoute` 对 chat 返回 `/agents/chat`,resume 仍返回 `/resume`。

### D3 简历工作台独立

- 保留 ResumeView 的简历列表/预览;resume agent 工作区工具已启用(前序变更),文件出现在同一工作区文件抽屉。

## Risks / Trade-offs

- [旧 `/chat` 书签] → 重定向兼容;历史会话从侧栏打开。
- [旧 localStorage chat 会话] → 不再自动恢复,但会话记录在工作区列表里,可手动打开。
- [AgentChat 与 ChatView 的细节差异] → 已移植 `/` 技能触发、会话标题、空状态/输入卡片;后续可继续微调。
- [resume agent 出现在统一页选择器] → 保留;简历工作台仍是完整入口。

## Migration Plan

1. 前端构建并部署 gateway;无数据迁移。
2. 验证 `/chat` 重定向、统一对话页、历史会话打开、简历页创建文件。
3. 回滚只需回退前端。

## Open Questions

（无。）
