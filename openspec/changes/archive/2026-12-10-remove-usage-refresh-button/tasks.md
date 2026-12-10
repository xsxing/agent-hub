# Tasks

## 1. 后端：模型调用级用量回调

- [x] 1.1 在 `agent-runtime/agent_runtime/framework/agent.py` 增加 `UsageSink` 类型与 `usage_sink` 参数，贯穿 `_GraphRuntime`、`_make_runtime`、`run`；在 `model_node` 每次 `_accumulate_message` 后计算本次调用增量（token、缓存 token、耗时、调用次数）并回调；验证：`uv run pytest tests/test_agent_framework_runtime.py -q` 通过，并新增用例断言假模型返回 usage 时 sink 收到正确增量与 agent 名
- [x] 1.2 在 `framework/orchestration.py` 的 `run_orchestrated` 父运行、delegate 子运行与 handoff 中透传 `usage_sink`；验证：`uv run pytest tests/test_agent_orchestration.py -q` 通过，并新增用例断言子 agent 的用量增量到达同一 sink

## 2. 后端：移除金额计算与字段

- [x] 2.1 删除 `framework/llm.py` 的 `LLMResponse.cost`/`cost_basis`、litellm 定价查询与 `completion_cost` 调用、流式成本参数，删除 `llm_adapter.py` 的 `gateway_cost`/`gateway_cost_basis` 元数据，删除 `framework/models.py` 中 `Usage.cost`/`cost_basis`；验证：`rg "completion_cost|model_cost|gateway_cost|cost_basis" agent-runtime/agent_runtime` 无匹配，`uv run pytest tests/test_agent_framework_llm.py tests/test_agent_framework_models.py -q` 通过
- [x] 2.2 删除运行时与聚合中的金额逻辑：`framework/agent.py` 的 `_merge_cost_basis`、成本累加与 `_usage_from_state` 金额字段，`framework/orchestration.py` 的 `_add_usage` 金额合并，`framework/persistence.py` 的 `RunStore.usage` 金额累加与 `cost_basis`，`app.py` `_finish_run_with_diagnostics` 中的 `cost_basis` 清理项；验证：`uv run pytest tests/test_agent_framework_runtime.py tests/test_agent_orchestration.py tests/test_agent_persistence.py -q` 通过
- [x] 2.3 更新后端测试：删除金额与成本口径断言，改为断言 `/usage` 响应与运行指标不含 `cost`/`cost_basis`，缓存 token 与命中率保持一致；验证：`uv run pytest tests/test_agent_framework_api.py tests/test_agent_persistence.py -q` 通过

## 3. 后端：SSE `usage` 事件

- [x] 3.1 在 `app.py` 的 `_run_agent_turn` 接收并透传 `usage_sink`；在 `_sse_stream` 的 `run_ready` 读取一次 `RunStore.usage` 作为基线，累加增量并 `queue.put(("usage", snapshot))`，快照字段与 `/usage` 一致（不含金额）且包含 `runs`；验证：`uv run pytest tests/test_agent_streaming.py -q` 通过
- [x] 3.2 在 `tests/test_agent_streaming.py` 增加用例：脚本化两级模型调用（含工具轮）时客户端按序收到 `usage` 事件、数值为基线加当前运行累计且不含金额字段；并断言事件记录中不出现 `usage` 事件；验证：新增用例与既有流式用例全部通过

## 4. 前端：移除刷新按钮与金额

- [x] 4.1 在 `web-console/src/components/UsagePanel.vue` 删除「刷新」按钮、`refresh` 事件与 `.usage-refresh` 样式，同时删除成本摘要、成本明细、`COST_BASIS_LABELS` 与 `formatCost`；验证：`rg "刷新|usage-refresh|成本|formatCost|costBasis" web-console/src/components/UsagePanel.vue` 无匹配
- [x] 4.2 更新 `UsagePanel.spec.js`：删除刷新事件、成本与成本口径用例，新增“不渲染刷新按钮”“不显示金额”断言，保留 token、缓存与命中率断言；验证：`cd web-console && npx vitest run src/components/UsagePanel.spec.js` 全部通过
- [x] 4.3 移除 `AgentChat.vue`、`ResumeView.vue` 中 `UsagePanel` 的 `@refresh` 绑定与不再使用的 `loadUsage` 解构；并删除 `useConversation.normalizeUsage` 的 `cost`/`costBasis` 归一化；验证：`rg "@refresh|loadUsage|costBasis" web-console/src/components/AgentChat.vue web-console/src/views/ResumeView.vue web-console/src/composables/useConversation.js` 无匹配（`loadUsage` 仅允许保留定义与自动调用）

## 5. 前端：流式用量与错误提示

- [x] 5.1 在 `web-console/src/composables/useConversation.js` 的 `consumeStream` 增加 `usage` 分支（`normalizeUsage` 后替换 `usage`）；`loadUsage` 移除 `silent` 分支、失败始终写入可读 `usageError`；`refreshAfterRun` 在 `requires_approval` 时跳过用量重载以保留实时快照；验证：`cd web-console && npx vitest run src/composables/useConversation.spec.js` 通过
- [x] 5.2 在 `useConversation.spec.js` 增加用例：`usage` 事件更新用量状态且不含金额字段；completed 后调用 `/usage` 覆盖；requires_approval 后不重载、保留快照；`getAgentUsage` 失败时 `usageError` 可读且 `usageLoading` 复位；验证：新增与既有用例全部通过

## 6. 文档

- [x] 6.1 更新 `web-console/README.md`、`README.md`、`docs/agent-framework.md`、`docs/api-reference.md`：说明无手动刷新、运行中按模型调用实时更新、只展示 token/缓存/命中率、前后端均不再计算或返回金额；验证：文档中不再出现用量面板金额、成本口径或手动刷新的描述

## 7. 集成验证

- [x] 7.1 运行 `uv run pytest tests/test_agent_streaming.py tests/test_agent_framework_runtime.py tests/test_agent_orchestration.py tests/test_agent_framework_llm.py tests/test_agent_framework_models.py tests/test_agent_framework_api.py tests/test_agent_persistence.py -q`、`cd web-console && npm test` 与 `npm run build`，确认全部通过
- [x] 7.2 在 `/agents/chat` 与 `/resume` 观察：无「刷新」按钮、无金额；带工具的多轮运行中每次模型调用结束后用量增加；运行完成后与 `/usage` 一致且响应不含 `cost`/`cost_basis`；模拟用量接口失败时显示可读错误且输入/历史仍可用

## Workflow follow-up

- 实现完成后按项目评审要求归档该变更，并验证归档结果。
