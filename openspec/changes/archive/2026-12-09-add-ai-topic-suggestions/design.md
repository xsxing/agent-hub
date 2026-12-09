# Design

## Context

- 现有建议动作是简历专用规则：`agent-runtime/agent_runtime/suggest_actions.py` 的纯函数 `suggest_actions(reply, executed_tools)`，由 `AgentSpec.suggest_actions: bool` 控制，只在 `app.py` 的两处 completed payload 中调用（`_run_agent_turn` 与审批恢复后的 `_resume_run`）。
- 普通 agent（chat / general / planner / executor / planning）目前不设置该标志，响应里没有 `suggested_actions`。
- 前端 `useConversation` 已有 `suggestedActions` ref、形状防御（`normalizeActions`）与发送即清空逻辑，`ResumeView` 已渲染按钮；`AgentChat` 完全没有消费该字段。
- 已有一次"回复后用当前模型再做一次小调用"的成熟模式：`session_titles.py` 通过 `gateway.chat(prompt, None, replace(config, temperature=..., reasoning_effort=None))` + `asyncio.wait_for` + 失败只记日志实现。话题推荐沿用同一模式。
- 约束：`AgentSpec` 是 `extra="forbid"` 的 frozen model；统一 run 响应不能因增强字段改变错误契约；简历规则推荐必须保持不变。

## Goals / Non-Goals

**Goals:**

- 普通对话每轮成功回复后生成 2–3 个与本轮话题相关的中文追问，形状与简历建议动作一致，前端复用同一套按钮渲染与发送路径。
- 推荐生成完全失败隔离：超时、解析失败、模型错误、取消、循环上限都只导致空数组，不改变回复与状态。
- 建议来源在配置层显式二选一，避免简历规则与 AI 生成同时触发。

**Non-Goals:**

- 不改简历规则推荐的内容与触发条件。
- 不做"点击按钮直接执行动作"的快捷接口；按钮仍只是预填并发送一条用户消息。
- 不把推荐结果持久化到消息或会话；刷新历史后不恢复旧按钮（与简历现状一致）。
- 不改 SSE 事件协议；推荐仍随 `done` 事件的 payload 返回。

## Decisions

### D1：用 `suggestion_mode` 取代布尔开关

`AgentSpec` 增加 `suggestion_mode: Literal["none", "resume", "ai"] = "none"`，移除原 `suggest_actions: bool`。简历 preset 设为 `resume`，其余五个 agent 设为 `ai`。

理由：两种推荐互斥且实现来源不同，用一个枚举表达比"两个 bool"更不容易配错；旧标志只被简历 preset 使用，内部重构面很小。备选方案是新增 `suggest_topics: bool` 与旧字段并存，但会产生"两个开关都为 true 时谁生效"的歧义，弃用。

### D2：新增独立的话题推荐调用，而不是扩展规则

新增 `agent-runtime/agent_runtime/topic_suggestions.py`，提供：

- `build_suggestions_prompt(user_message, assistant_reply) -> list[dict]`：系统提示要求"根据最新一轮对话生成 2–3 个用户可能想继续问的中文问题，每个含简短 `label` 与完整 `message`，只输出 JSON 数组"；用户内容为本轮用户消息与助手回复的截断文本。
- `parse_suggestions(raw, max_items) -> list[dict]`：从模型输出中提取第一个 JSON 数组（容忍 ```json 代码块与前后解释），逐项校验非空 `label`/`message`、去重、截断，补 `action: "topic_<n>"`；任何异常返回 `[]`。
- `generate_topic_suggestions(*, gateway, config, user_message, assistant_reply, settings) -> list[dict]`：用当前会话的 `gateway` 与 `LLMConfig`（温度 0.4、`reasoning_effort=None`），`asyncio.wait_for` 施加 `AGENT_TOPIC_SUGGESTIONS_TIMEOUT`，异常只记 warning 并返回 `[]`。

理由：规则函数无法判断本轮话题；让主模型在回复里附带结构化推荐会污染流式正文并增加解析难度。独立小调用与 `session_titles.py` 的模式一致，失败面可控。备选方案是复用规则模板生成"展开讲讲/举个例子"等通用问题，但用户明确要"话题相关"，弃用。

### D3：在统一 payload 处集中接入，按运行状态短路

把建议动作的写入集中为一个异步 helper（例如 `_attach_suggested_actions`），由 `_run_agent_turn` 与 `_resume_run` 在构造 completed payload 时调用：

- `suggestion_mode == "resume"`：保持现状，同步调用规则 `suggest_actions(reply, executed_tools)`。
- `suggestion_mode == "ai"` 且 `stop_reason` 不属于 `error` / `cancelled` / 工具循环上限且 `reply` 非空：`await generate_topic_suggestions(...)`；`user_message` 取本轮消息，审批恢复路径取该会话最后一条 user 消息。
- 其他情况：写入空数组或省略字段（前端等价处理）。

理由：两个入口目前各自重复 `if agent.suggest_actions` 分支，集中后不会出现"同步端点有、流式/审批恢复没有"的偏差。生成放在 checkpoint 之前的等待窗口内，必要时可与 checkpoint 创建并发以摊薄延迟；本期先保持顺序实现，逻辑更简单。

### D4：前端抽取共享按钮组件，`AgentChat` 复用简历交互语义

新增 `web-console/src/components/SuggestedActions.vue`：props 为 `actions` 与 `disabled`，按 `label` 渲染按钮组（`role="group"`），点击时 emit 当前 action；空数组或形状不符时不渲染。`ResumeView` 改为使用该组件（视觉与交互保持不变），`AgentChat` 在错误条之后、`footer` 之前接入，从 `useConversation` 解构 `suggestedActions`，点击回调调用 `sendUserMessage(action.message)` 后刷新会话列表。

理由：两处渲染逻辑完全相同，抽组件可以只写一份样式；`useConversation` 已在每次发送开始时清空 `suggestedActions`、在 `done`/同步结果里做形状防御，前端只需补渲染层；点击与手工输入走同一条发送路径，权限、审批、计费逻辑不变。组件可独立单测，不依赖 AgentChat 的大量 API/路由装配。

### D5：配置沿用 `AGENT_*` 环境变量风格

`Settings` 增加 `topic_suggestions_enabled: bool = True`、`topic_suggestions_timeout: int = 5`、`topic_suggestions_max: int = 3`，分别映射 `AGENT_TOPIC_SUGGESTIONS_ENABLED` / `AGENT_TOPIC_SUGGESTIONS_TIMEOUT` / `AGENT_TOPIC_SUGGESTIONS_MAX`。关闭时 `ai` 模式不调用模型并返回空数组。

理由：与 `AGENT_SESSION_TITLE_*` 一致，运维可以在不重新构建前端的情况下降级或调参。

### D6：测试默认关闭生成，避免污染既有脚本化网关

`tests/conftest.py` 增加与 `configure_session_titles` 同形的 autouse fixture，默认把 `AGENT_TOPIC_SUGGESTIONS_ENABLED` 设为 `false`；话题推荐专属测试覆盖 `topic_suggestions_enabled=True` 后再断言。文档（`docs/operations.md`）同步登记三个新环境变量。

理由：大量端点测试依赖 `FakeGateway.script` 的固定响应序列，若每轮多一次推荐调用会打乱脚本与调用次数断言；默认关闭能把影响限制在新增用例。

## Risks / Trade-offs

- 每轮多一次模型调用，增加 token 成本与 `done` 事件延迟 → 采用短提示、最多 3 项、默认 5 秒超时；可整体关闭。回复文本已通过流式先到用户，等待只影响按钮出现与输入解锁；若后续实测延迟不可接受，可再评估"done 之后单独发 suggestions 事件"的协议扩展。
- 模型输出不是合法 JSON 或夹带解释 → 解析器只提取第一个 JSON 数组并逐项校验，失败回退空数组，不影响主回复。
- 推荐可能重复或偏离话题 → 提示词约束"围绕本轮主题、不与用户已问重复"，解析阶段按 `message` 去重；点击只是发送消息，不会绕过审批或直接执行工具。
- 审批恢复路径没有请求体里的用户消息 → 从会话历史读取最后一条 user 消息；读取失败时仍可仅凭助手回复生成，最坏情况返回空数组。
- `suggestion_mode` 重构触及冻结模型 → 同步更新简历 preset 与相关测试；内部字段无外部兼容负担。

## Migration Plan

- 无数据库迁移。新字段与配置都有默认值，旧会话无需处理。
- 部署顺序：先发布 agent-runtime（新字段生效，普通对话开始带 `suggested_actions`），再发布 web-console（按钮渲染）。前端先上也不会出错，因为字段缺失时按无推荐处理。
- 回滚：优先设 `AGENT_TOPIC_SUGGESTIONS_ENABLED=false` 即时关闭生成；如需完全回滚再回退代码，不影响已存会话与简历规则推荐。

## Open Questions

（无）

## 实施后验证（2026-12-09）

- 后端全量：`uv run pytest -q` → **1144 passed**。
- 前端全量：`cd web-console && npm test` → Node 32 passed + Vitest 117 passed；`npm run build` 无警告。
- 真实栈（本地 docker compose，nginx 8080/3000 + 真实 DeepSeek）：
  - `agent-runtime` 重新构建并重启；`gateway` 使用 `NPM_REGISTRY=https://registry.npmjs.org` 重新构建（本环境 npmmirror 被网络策略拦截）。
  - `POST /api/agents/chat/chat` 返回 3 条相关推荐：RAG 与微调区别 / 如何搭建 RAG / 怎么评估效果。
  - 浏览器点击「RAG 怎么用它」后，其 `message`（完整问句）作为用户消息发送并获得回复；旧按钮消失，新回复产生 3 条新推荐。
  - 简历端点仍返回规则推荐：保存这份简历 / 换一种排版风格 / 优化工作经历描述。
  - 浏览器控制台 0 error / 0 warning。
  - 关闭开关由 `tests/test_agent_topic_suggestions_disabled.py` 覆盖：返回空数组且不调用推荐模型。
