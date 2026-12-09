# Proposal

## Why

简历对话在回复后会给出一组可点击的后续动作，普通对话（chat / general / planner / executor / planning）却没有任何引导，用户每轮都要自己想下一句问什么。给普通对话补上基于本轮上下文的 AI 话题推荐，可以把"继续聊下去"的成本降下来，也让所有 agent 的对话体验保持一致。

## What Changes

- `agent-runtime` 新增话题推荐生成模块：用当前会话模型，读取最新用户消息与助手回复，生成 2–3 个相关追问（中文 `label` + 可直接发送的 `message`），带超时与失败降级。
- `AgentSpec` 的建议行为显式化为 `suggestion_mode`（`none` / `resume` / `ai`）：简历 agent 继续使用现有规则推荐（`resume`），其余 agent 使用 AI 话题推荐（`ai`）。
- 统一 run 响应：`status=completed` 的非简历 agent 也返回 `suggested_actions`，形状沿用 `[{action, label, message}]`；生成失败、超时、取消或循环上限时返回空数组，不影响回复本身。
- 新增配置：`AGENT_TOPIC_SUGGESTIONS_ENABLED`（默认 true）、`AGENT_TOPIC_SUGGESTIONS_TIMEOUT`（默认 5 秒）、`AGENT_TOPIC_SUGGESTIONS_MAX`（默认 3）。
- `web-console` 的普通对话面板 `AgentChat` 在输入框上方渲染 `suggestedActions` 按钮；点击走与手工输入相同的 `sendUserMessage` 路径，新消息发送后清空。
- 测试：推荐解析与降级的后端单测、统一端点响应断言、前端构建与提交流程校验。

## Capabilities

### New Capabilities

- `conversational-topic-suggestions`: 非简历 agent 的每一轮成功回复附带 AI 生成的相关话题推荐，前端渲染为可点击按钮并复用普通发送路径。

### Modified Capabilities

- `agent-runtime`: 统一 Agent API 的 `status=completed` 结果对非简历 agent 也可携带 `suggested_actions`，并明确失败/取消时的降级行为。

## Impact

- 后端：`agent-runtime/agent_runtime/framework/models.py`（`AgentSpec.suggestion_mode`）、`framework/presets/*.py`（chat / general / planning / resume）、`framework/config.py`（新配置）、`app.py`（两处 completed payload 接入推荐生成）、新增 `topic_suggestions.py`。
- 前端：`web-console/src/components/AgentChat.vue`（渲染与点击发送）、复用现有 `useConversation.suggestedActions` 与形状防御。
- 测试：`tests/test_agent_topic_suggestions.py`（新增）、`tests/test_agent_framework_api.py`（端点断言）、前端构建。
- 兼容性：`suggested_actions` 仍是可选字段，缺失或空数组时前端不渲染；简历对话行为不变。
