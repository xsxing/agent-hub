# Proposal

## Why

会话用量面板目前在会话加载、运行结束、审批决策结束与 checkpoint 恢复后才刷新，运行过程中看不到 token 与缓存的变化；面板右上角的手动「刷新」按钮既重复又无法解决运行中无数据的问题。面板展示的金额还依赖会持续调整的供应商单价，后端为计算金额维护价格表，既容易过期又会误导使用方。本次移除刷新按钮和金额（前端展示与后端计算/返回），只保留 token 用量、缓存用量与缓存命中率，并让流式运行在每次模型调用结束后把最新累计用量推送到面板。

## What Changes

- **移除手动刷新**：删除 `UsagePanel.vue` 的「刷新」按钮、`refresh` 事件与相关样式；移除 `AgentChat.vue`、`ResumeView.vue` 的 `@refresh` 绑定与无用解构。
- **前后端移除金额**：前端删除摘要/明细中的金额与成本口径；后端删除网关的单价查询与成本计算、`LLMResponse` / `Usage` 的 `cost`/`cost_basis`、运行指标的金额字段、`/usage` 聚合与响应中的金额字段。保留 token、缓存 token、命中率、耗时、调用次数、运行数与缓存重置原因。
- **流式用量事件**：Agent Runtime 在每次模型调用结束后，通过现有 SSE 流推送 `usage` 事件；事件携带会话累计用量（既有已完成运行 + 本次运行截至目前），字段与 `GET /api/agents/<name>/chat/<sid>/usage` 一致。该事件仅用于传输，MUST NOT 写入事件记录。
- **运行时用量回调**：模型节点按调用增量（delta）上报用量，经 `run` / `run_orchestrated` 透传；planning 委派与 handoff 的子 agent 用量同样计入同一条流。
- **前端实时更新**：`useConversation` 消费 `usage` 事件并直接替换用量状态；运行以 `completed` 结束后仍以 `/usage` 聚合结果为准；审批中断时保留最后一次实时快照，避免被不含本次运行的聚合结果覆盖。
- **失败提示**：自动刷新失败时继续显示可读错误（无重试按钮），不阻塞对话。
- 更新前端与后端测试、`web-console/README.md`、`README.md`、`docs/agent-framework.md` 与 `docs/api-reference.md`。

## Capabilities

### New Capabilities

（无。）

### Modified Capabilities

- `agent-llm-gateway`: 「用量指标」与「流式工具调用与用量聚合」移除成本记录与成本口径。
- `prompt-cache`: 「缓存命中率与成本」改为「缓存命中率」，移除成本计算与返回。
- `agent-runtime`: 「流式事件契约」新增 `usage` 事件；「流式运行与同步运行结果一致」明确该事件属于传输层、不写入事件记录。
- `workspace-console`: 「会话用量摘要与明细」移除金额与成本口径展示；「用量刷新与降级」改为不提供手动刷新控件；新增流式运行中用量实时更新与缓存重置原因可读要求，移除原「成本口径与缓存重置原因可读」要求。

## Impact

- 后端网关：`agent-runtime/agent_runtime/framework/llm.py`、`llm_adapter.py`。
- 后端运行与持久化：`framework/models.py`、`framework/agent.py`、`framework/orchestration.py`、`framework/persistence.py`、`app.py`。
- 前端：`web-console/src/components/UsagePanel.vue`、`AgentChat.vue`、`views/ResumeView.vue`、`composables/useConversation.js`。
- 测试：`tests/test_agent_framework_llm.py`、`test_agent_framework_runtime.py`、`test_agent_framework_models.py`、`test_agent_framework_api.py`、`test_agent_orchestration.py`、`test_agent_persistence.py`、`test_agent_streaming.py`，以及 `web-console` 的 `UsagePanel.spec.js` 与 `useConversation.spec.js`。
- 文档：`web-console/README.md`、`README.md`、`docs/agent-framework.md`、`docs/api-reference.md`。
- 无数据库 schema 变更；历史 `agent_runs.metrics` 中的 `cost`/`cost_basis` 键保留但不再读取或聚合。同步端点与 SSE 传输机制不变，SSE 仅新增一种事件。
