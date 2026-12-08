# Proposal

## Why

后端已提供 `GET /api/agents/<name>/chat/<sid>/usage`，包含 token 消耗、成本、缓存命中/未命中/写入 token、命中率、成本口径与缓存重置原因；但 `/agents/chat` 与 `/resume` 页面只有上下文占用面板，用户看不到这些数据。需要把会话用量与缓存使用率做成可见、可刷新、可解释的面板。

## What Changes

- 新增 `UsagePanel.vue`，在 `/agents/chat` 与 `/resume` 的上下文面板下方展示会话用量。
- 紧凑摘要展示输入/输出 token、成本与缓存命中率（可用时）；展开明细展示总 token、缓存命中/未命中/写入 token、成本口径、耗时、模型调用次数、运行数与缓存重置原因。
- `useConversation` 增加 `usage` / `usageLoading` / `usageError` / `loadUsage`，在会话加载、成功运行结束、审批决策结束与 checkpoint 恢复后刷新，并支持手动刷新。
- 降级：供应商未上报缓存字段时显示“未上报”，不伪造 0% 命中率；无运行数据显示空状态；加载失败显示可读错误且不阻塞对话。
- 补充 composable/API/组件测试与前端 README、框架文档。

## Capabilities

### New Capabilities

（无。）

### Modified Capabilities

- `workspace-console`: 增加聊天与简历页的会话用量与缓存面板、刷新与降级行为。

## Impact

- 前端：`web-console/src/components/UsagePanel.vue`（新增）、`composables/useConversation.js`、`components/AgentChat.vue`、`views/ResumeView.vue`、`api/agent.js`（复用现有 `getAgentUsage`）。
- 测试：`useConversation.spec.js` / `useConversation.stream.spec.js`、新增 `UsagePanel.spec.js`、`api/agent.spec.js`。
- 文档：`web-console/README.md`、`docs/agent-framework.md`。
- 无后端/数据库变更。
