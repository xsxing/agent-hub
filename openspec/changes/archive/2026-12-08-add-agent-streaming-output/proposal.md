# Proposal

## Why

聊天页与简历页目前都是「同步请求 → 等待完整 reply → 一次性渲染」：模型调用是非流式的 `await model.ainvoke(...)`，后端跑完整个图才返回，前端在此期间只能显示 loading。长回复、多轮工具调用与 planning 编排场景下首字延迟高、用户无法感知进度，体验明显落后于主流对话产品。

## What Changes

- agent-runtime 新增 `POST /api/agents/{agent_name}/chat/stream` 流式端点，以 SSE 实时推送：文本增量 `delta`、工具状态 `tool_status`、审批中断 `approval`、完成 `done`、错误 `error`。
- 保留现有同步端点 `POST /api/agents/{agent_name}/chat` 与审批决策、事件回放等接口，行为不变，保证向后兼容与既有测试。
- 模型网关增加流式调用能力：DeepSeek / GLM / 自定义供应商均支持，litellm 与 OpenAI 兼容兜底实现语义一致；流式过程中聚合 tool_calls 与 usage。
- agent 运行时在模型节点消费流式分片，转发文本增量；现有 `tool_call` / `tool_result` 事件同时作为工具状态推送。planning 编排的子 agent token 流 MUST 透传到同一响应。
- 前端 chat 与 resume 改用流式渲染：助手气泡逐段增长、工具执行期间展示轻量状态；审批卡片、错误提示、取消、会话失效重试等既有语义保持。
- 网关 nginx 对流式路径关闭代理缓冲并延长读超时；开发用 Vite 代理确认可透传 SSE。

## Capabilities

### New Capabilities

<!-- 本变更不新增能力，全部落在既有能力的契约上。 -->

### Modified Capabilities

- `agent-runtime`: 统一 Agent API 增加流式运行端点；定义流式事件序列、断连与取消、与同步端点的一致性。
- `agent-llm-gateway`: 模型网关增加流式调用契约（分片文本、工具调用聚合、用量与错误分类）。
- `workspace-console`: 聊天与简历页面增加增量渲染、工具状态展示，并保持审批/错误/取消/重试语义。

## Impact

- 后端：`agent-runtime/agent_runtime/app.py`、`framework/agent.py`、`framework/llm_adapter.py`、`framework/llm.py`、`framework/orchestration.py`。
- 前端：`web-console/src/api/agent.js`、`composables/useConversation.js`、`components/AgentChat.vue`、`views/ResumeView.vue`（及消息渲染组件）。
- 代理：`gateway/nginx/default.conf.template`；`web-console/vite.config.js` 需验证。
- 依赖：无新增第三方依赖；沿用 litellm / openai SDK 的流式能力。
- 兼容性：同步端点与既有事件/审批/断点接口保持不变；流式端点为新增路径。
