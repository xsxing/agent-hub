# Design

## Context

- 网关 `LitellmGateway` / `OpenAICompatibleGateway` 只解析 `content`、`tool_calls`、usage、成本与耗时；`_stream_delta` 只取 `delta.content` 与 `delta.tool_calls`，思考字段被忽略。
- `LLMGatewayChatModel` 把网关响应转成 `AIMessage`，流式只把正文增量转成 `AIMessageChunk`；图运行时 `model_node` 通过 `token_sink` 推送正文增量。
- 运行结果 `AgentResult` 只有 `reply`、事件、用量、诊断；`assistant_message` 事件只有 `content`。
- 助手消息由 `history.append_message` 写入 `messages`（role/content），`as_dict` 返回给历史接口；前端 `mapHistory` 只映射 role/content。
- 前端 `MessageBubble` 只渲染正文 Markdown；流式逻辑在 `useConversation` 的 `consumeStream` 中处理 `delta`/`tool_status`/`approval`/`done`/`error`。
- Agent Runtime 的 Alembic head 为 `d5e6f7a8b9c0`；本次新增可空列，additive 迁移。

## Goals / Non-Goals

**Goals:**

- 从同步/流式响应中可靠提取思考内容，并与正文严格分离。
- 思考内容随运行累计、流式推送、持久化并在历史中恢复。
- 聊天与简历页都能展示可折叠的思考过程，流式期间实时更新。
- 无思考内容、非推理模型、旧消息与旧客户端均保持兼容。

**Non-Goals:**

- 不主动构造或模拟思考内容；不修改供应商的思考开关。
- 不做思考内容的单独 token 计费/用量拆分；沿用现有 completion token。
- 不做跨会话搜索、导出或思考内容编辑器。
- 不改变工具调用、审批、压缩与 memory 的现有语义。

## Decisions

### D1: 思考内容作为独立字段

`LLMResponse` 与 `LLMStreamEvent` 增加 `reasoning: str = ""`。网关用统一 helper 从 dict / 对象 / litellm `model_extra` 中读取 `reasoning_content`、`reasoning`、`thinking`，只返回字符串。思考内容不进入 `content`，避免正文渲染与工具解析被污染。

**替代方案**：把思考拼进正文再在 UI 拆分。否决原因：会破坏 Markdown、工具调用与用量语义，且无法可靠区分。

### D2: 流式只推思考增量，结束时给完整内容

`_stream_delta` 返回正文、思考、工具分片与 usage；流消费者先产出 `LLMStreamEvent(reasoning=...)`，再产出 `text` 事件；结束 `LLMResponse` 携带完整思考。`LLMGatewayChatModel._astream` 通过 `reasoning_sink` 把增量交给运行时，同时在结束 chunk 的 `additional_kwargs["reasoning_content"]` 中携带完整思考，供图状态持久化。

**替代方案**：把思考塞进 `AIMessageChunk.content`。否决原因：会污染正文累加与流式文本回调。

### D3: 运行时按运行累计

`AgentGraphState` 增加 `reasoning`；`model_node` 从最终 `AIMessage` 的 `additional_kwargs` 读取本次思考，按 `\n\n` 追加到状态；`AgentResult` 增加 `reasoning`；`assistant_message` 事件增加 `reasoning`。编排结果合并父/子非空思考，保证规划/交接场景不丢失。

### D4: 持久化与历史

`messages` 增加可空 `reasoning` 列；`append_message` 接受 `reasoning`；`as_dict` 返回该字段；Alembic 迁移 additive。成功运行结束时写入助手消息与思考；同步响应与 `done` 事件都返回 `reasoning`。持久化与事件写入前使用现有凭据过滤 helper 清除 Bearer 令牌、API Key 与认证请求头；流式增量本身只发给当前用户，不做逐字符改写。

### D5: 前端可折叠思考块

`MessageBubble` 增加 `reasoning` 与 `streaming` 属性，渲染原生 `<details>` 风格的思考块（或小型 `ThinkingBlock` 组件）。流式期间默认展开并随 `reasoning` 事件增量更新；正文开始或 `done` 后默认收起，用户可随时展开。历史消息的 `reasoning` 由 `mapHistory` 映射；无内容时不渲染。思考内容走与正文相同的 `MarkdownView` 消毒链路。

### D6: 兼容与降级

思考字段全部为可空/可选；旧消息 `reasoning=NULL` 不渲染；旧客户端忽略新的 `reasoning` SSE 事件与响应字段；非推理模型不返回思考时不产生空区块。迁移失败或旧库未迁移时，应用启动自检仍按既有逻辑处理。

### D7: 推理模型可选性

DeepSeek 的 `/models` 当前不返回 `deepseek-reasoner`，但该模型可正常调用并返回思考内容。把 `deepseek-reasoner` 加入 DeepSeek 预设的 `fallback_models`，并在“拉取模型”与“模型选项”两处用内置清单补齐缺失的已知 id；同 id 的供应商条目优先且不重复，实时来源标记保持不变。这样管理员保存配置、会话模型切换都能选到推理模型。

## Risks / Trade-offs

- [不同供应商的思考字段名不一致] → 统一 helper 兼容 `reasoning_content` / `reasoning` / `thinking` 与 dict/对象形态；未识别时不报错。
- [思考内容可能很长] → UI 思考块设置最大高度与滚动，默认收起；持久化为文本，受现有消息保留策略约束。
- [工具循环产生多段思考] → 按顺序用分隔符合并；UI 可读性优先于逐段区分。
- [编排场景父子 agent 思考混杂] → 合并非空内容；不改变现有 handoff/delegate 语义。
- [思考内容可能包含凭据] → 持久化与事件写入前过滤；流式显示仅限当前登录用户。
- [迁移遗漏导致写入失败] → 迁移为可空列；部署顺序先迁移后上线；测试库自动迁移。
- [非推理模型没有思考] → 不渲染区块，用户可选择 `deepseek-reasoner` 等模型。

## Migration Plan

1. 先执行 Agent Runtime Alembic 迁移，新增可空 `messages.reasoning`。
2. 再部署网关/运行时/前端；旧消息与旧客户端安全兼容。
3. 回滚：回退应用版本；列可保留（可空），不影响旧代码；必要时执行 downgrade 删除列。
