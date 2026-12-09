# Tasks

## 1. 后端配置与 Agent 模型

- [x] 1.1 `agent-runtime/agent_runtime/framework/config.py` 增加 `topic_suggestions_enabled`（默认 true）、`topic_suggestions_timeout`（默认 5，≥1）、`topic_suggestions_max`（默认 3，≥1）及 `AGENT_TOPIC_SUGGESTIONS_*` 环境变量解析；在 `tests/test_agent_framework_config.py` 增加默认值、环境变量覆盖与非法值用例。验证：`uv run pytest -q tests/test_agent_framework_config.py` 通过。
- [x] 1.2 `agent-runtime/agent_runtime/framework/models.py` 用 `suggestion_mode: Literal["none", "resume", "ai"] = "none"` 取代 `suggest_actions: bool`；`presets/resume.py` 设 `resume`，`presets/chat.py`、`presets/general.py`、`presets/planning.py` 中的五个普通 agent 设 `ai`。验证：`uv run pytest -q tests/test_agent_framework_models.py tests/test_agent_framework_api.py` 无回归。
- [x] 1.3 `tests/conftest.py` 增加 autouse fixture，默认设置 `AGENT_TOPIC_SUGGESTIONS_ENABLED=false`（话题推荐专属用例覆盖为 true）；`docs/operations.md` 环境变量表登记三个新变量。验证：`uv run pytest -q tests/test_agent_framework_api.py` 通过，且 `rg 'AGENT_TOPIC_SUGGESTIONS' docs/operations.md` 命中三条。

## 2. 话题推荐生成与端点接入

- [x] 2.1 新增 `agent-runtime/agent_runtime/topic_suggestions.py`：`build_suggestions_prompt`、`parse_suggestions`（容忍 ```json 代码块与前后解释、校验 `label`/`message`、去重、按上限截断、补 `action`）、`generate_topic_suggestions`（使用当前会话 gateway 与 `reasoning_effort=None` 的配置副本，`asyncio.wait_for` 施加超时，异常只记 warning 并返回 `[]`）；新增 `tests/test_agent_topic_suggestions.py` 覆盖正常 JSON、带代码块、非法 JSON、缺字段、重复、超上限、超时与调用异常。验证：`uv run pytest -q tests/test_agent_topic_suggestions.py` 通过。
- [x] 2.2 `agent-runtime/agent_runtime/app.py` 增加 `_attach_suggested_actions` 辅助函数，并在 `_run_agent_turn` 与 `_resume_run` 的 completed payload 中调用：`resume` 模式继续调用规则 `suggest_actions`；`ai` 模式在 `error`/`cancelled`/`loop_cap` 或空回复时不生成，审批恢复路径取该会话最后一条 user 消息；生成失败只影响 `suggested_actions`。在 `tests/test_agent_framework_api.py` 增加普通 agent 带推荐、关闭时为空、模型输出无效/超时为空、简历规则不变的用例。验证：`uv run pytest -q tests/test_agent_framework_api.py tests/test_agent_suggest_actions.py` 通过。

## 3. 前端共享按钮与普通对话接入

- [x] 3.1 新增 `web-console/src/components/SuggestedActions.vue`（props `actions`/`disabled`，按 `label` 渲染，点击 emit action，空数组或形状不符不渲染）与 `SuggestedActions.spec.js`（渲染、空数组、形状不符、点击 emit、disabled）；`ResumeView.vue` 改用该组件并保持现有视觉与点击行为。验证：`cd web-console && npx vitest run src/components/SuggestedActions.spec.js && npm run build` 通过。
- [x] 3.2 `web-console/src/components/AgentChat.vue` 从 `useConversation` 解构 `suggestedActions`，在错误条之后、输入框之前接入 `SuggestedActions`，点击调用 `sendUserMessage(action.message)` 并刷新会话列表，`busy` 时禁用。验证：`cd web-console && npm run build` 无警告；`useConversation.stream.spec.js` 既有 `suggested_actions` 断言仍通过。

## 4. 集成验证

- [x] 4.1 运行后端全量 `uv run pytest -q`、前端 `cd web-console && npm test && npm run build`；在真实栈（nginx 8080 + 真实模型）验收：普通对话回复后出现 2–3 个相关按钮、点击按普通消息发送、手工发送后按钮消失、简历对话按钮与旧行为一致、`AGENT_TOPIC_SUGGESTIONS_ENABLED=false` 时普通对话无按钮。验证：命令全绿并把验收结果补记到 `design.md` 的实施后验证段。

## Workflow follow-up

- 评审通过后归档本 change 并同步主 specs。
