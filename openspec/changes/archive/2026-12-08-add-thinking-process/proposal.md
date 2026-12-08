# Proposal

## Why

DeepSeek reasoner 与部分 OpenAI 兼容模型会返回 `reasoning_content` / `reasoning` 思考内容，但当前网关只解析正文与工具调用，思考内容被直接丢弃；前端也没有任何“思考过程”展示。用户选择推理模型后看不到模型如何得出结论，刷新会话后思考内容也无法恢复。

## What Changes

- 网关在同步与流式响应中提取思考内容（兼容 `reasoning_content` / `reasoning`），放入 `LLMResponse.reasoning` 与 `LLMStreamEvent.reasoning`；思考内容 MUST NOT 混入正文。
- 运行时按运行累计思考内容，写入 `assistant_message` 事件与 run 结果；流式端点新增 `reasoning` SSE 事件，正常结束的 `done` 携带完整 `reasoning`；编排场景合并父/子 agent 的思考内容。
- 助手消息持久化思考内容（`messages.reasoning` 可空列），历史接口返回；同步与流式结果保持一致；持久化前过滤令牌、API Key 与认证请求头。
- 前端在聊天与简历的助手气泡中展示可折叠「思考过程」：流式增量更新，正文开始或完成后可自动收起并随时展开；历史会话同样展示；没有思考内容时不显示。
- DeepSeek 预设补充 `deepseek-reasoner`，并在实时/已保存模型列表中补齐内置已知模型，保证设置页与会话模型切换能选到推理模型。
- 补充网关、运行时、API、前端测试与文档；说明需要选择会返回思考内容的模型（如 `deepseek-reasoner`）。

## Capabilities

### New Capabilities

（无。）

### Modified Capabilities

- `agent-llm-gateway`: 响应与流式事件增加思考内容解析和输出。
- `agent-runtime`: 增加思考过程事件、run 结果、消息持久化与历史返回。
- `workspace-console`: 聊天与简历页增加可折叠的思考过程展示。
- `model-provider-presets`: DeepSeek 预设与模型选项补充 `deepseek-reasoner` 等已知模型。

## Impact

- 后端：`framework/llm.py`、`framework/llm_adapter.py`、`framework/agent.py`、`framework/models.py`、`framework/orchestration.py`、`history.py`、`app.py`、Agent Runtime Alembic 迁移；`hub-server/model_config.py`、`model_config_admin.py` 补充推理模型。
- 数据：`messages` 新增可空 `reasoning` 列，additive 迁移。
- 前端：`MessageBubble.vue`（或新增思考块组件）、`useConversation.js`、`AgentChat.vue`、`ResumeView.vue` 及测试。
- 文档与测试：`docs/api-reference.md`、`docs/agent-framework.md`、前端 README、网关/运行时/API/组件测试。
