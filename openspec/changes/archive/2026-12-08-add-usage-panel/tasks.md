# Tasks

## 1. 用量状态与数据归一化

- [x] 1.1 在 `useConversation` 增加 `usage` / `usageLoading` / `usageError` 与 `normalizeUsage`，防御性处理 token、成本、缓存字段与重置原因；在 `useConversation.spec.js` 增加归一化测试并通过。
- [x] 1.2 增加 `loadUsage`（generation + sessionId 校验、自动静默/手动报错），在 `loadSession`、`refreshAfterRun`、checkpoint 恢复与 `clearSideState` 接入；增加“运行完成后刷新”和“清空会话”测试并通过。

## 2. 用量面板组件

- [x] 2.1 新增 `UsagePanel.vue`：紧凑摘要、展开明细、命中率 meter、成本口径与重置原因可读标签、加载/空/未上报/错误状态；新增 `UsagePanel.spec.js` 覆盖摘要、展开、未上报与空状态并通过。
- [x] 2.2 在 `AgentChat.vue` 与 `ResumeView.vue` 渲染 `UsagePanel` 并传入 `usage` / `usageLoading` / `usageError` / `loadUsage`；运行组件测试与 `npm run build` 通过。

## 3. 文档与验证

- [x] 3.1 更新 `web-console/README.md` 与 `docs/agent-framework.md` 的用量面板说明；按文档核对字段与交互一致。
- [x] 3.2 运行 `npm test`（或 `npx vitest run`）与 `npm run build` 全绿，并确认聊天与简历页均使用同一面板组件。
