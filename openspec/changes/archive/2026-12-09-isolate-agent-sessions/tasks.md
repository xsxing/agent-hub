# Tasks

## 1. 侧栏按 agent 过滤

- [x] 1.1 `web-console/src/components/WorkspaceSidebar.vue`：增加 `agent` prop 与顶部「当前 agent / 全部」切换；默认视图按 `session.agent === agent` 过滤（`agent` 为空回退全部），全部视图显示工作区全部会话；默认视图隐藏 agent 徽标，全部视图显示 `agentLabel` / `agentClass` 徽标；空状态文案区分当前 agent 与全部。新增 `WorkspaceSidebar.spec.js`：默认 chat 只显示 chat、resume 只显示 resume、空 agent 显示全部、当前 agent 无会话空状态、切到全部显示所有会话与徽标、切回当前 agent 收窄并隐藏徽标。验证：`cd web-console && npx vitest run src/components/WorkspaceSidebar.spec.js` 通过。

## 2. 页面接入

- [x] 2.1 `web-console/src/views/AgentView.vue` 给 `WorkspaceSidebar` 传 `:agent="selected"`；`web-console/src/views/ResumeView.vue` 传 `agent="resume"`。确认 `useWorkspacePanels.deleteSessions` 仍使用完整 `store.sessions`，删除工作区弹窗不受过滤影响。验证：`cd web-console && npm run build` 无警告，并在真实栈切换 Agent 观察侧栏即时收窄。

## 3. 集成验证与文档

- [x] 3.1 前端全量 `cd web-console && npm test && npm run build`；真实栈：chat 页默认只显示 chat 会话、resume 页默认只显示 resume 会话、顶部「全部」显示跨 agent 会话与徽标、切回当前 agent 恢复过滤、切换 Agent 列表刷新、当前 agent 无会话显示空状态、删除工作区弹窗仍列出全部会话、直接打开会话 URL 正常；更新 `README.md` 与 `docs/images/app-chat.png`（默认视图只显示当前 agent 且无徽标）。验证：命令全绿并把验收结果补记到 `design.md` 的实施后验证段。

## Workflow follow-up

- 评审通过后归档本 change 并同步主 specs。
