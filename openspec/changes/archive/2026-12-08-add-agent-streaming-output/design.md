# Design

## Context

动机见 `proposal.md`。当前实现的关键约束：

- chat / resume 均走 `POST /api/agents/{agent_name}/chat`，由 `_handle_agent` 同步跑完 LangGraph 后一次性返回（`agent-runtime/agent_runtime/app.py:1275`）。
- 模型节点调用 `runtime.model.ainvoke(messages)`（`framework/agent.py:399`）；`LLMGateway` 只有非流式 `chat`（`framework/llm.py`）。
- 运行事件经 `event_sink` 持久化；`tool_call` / `tool_result` / `approval_requested` 在运行过程中产生，但目前只落库、不回传实时性。
- planning 通过 `run_orchestrated` 内部递归调用 `run_agent`（`framework/orchestration.py:218,277,319`），子 agent 复用自己的 `ToolContext`，不会继承父级 `extra`。
- 前端 `useConversation` 在 `await send(...)` 后一次性写入助手气泡（`web-console/src/composables/useConversation.js:366`）。
- nginx `/api` 未关闭代理缓冲（`gateway/nginx/default.conf.template`）。

## Goals / Non-Goals

**Goals:**

- 新增真正基于模型 token 的流式输出，覆盖所有 agent（含 planning 编排）的文本与工具状态。
- 同步端点、事件/审批/checkpoint/历史接口保持不变，可随时回退。
- 断连、取消、错误、审批中断都有一致且可测试的语义。
- 不把 token 增量写入数据库，避免写放大。

**Non-Goals:**

- 不改造审批决策接口的响应方式（审批恢复仍为同步请求，第一版不流式）。
- 不引入 WebSocket 或消息队列等新基础设施。
- 不重构同步端点的现有行为与事件契约。
- 不处理浏览器不支持 `ReadableStream` 的场景（现代浏览器均支持）。

## Decisions

### D1：新增独立流式端点，保留同步端点

新增 `POST /api/agents/{agent_name}/chat/stream`，请求体复用 `ChatBody`，响应 `text/event-stream`。不通过 `Accept` 头改造既有端点。

- 理由：同步端点是既有测试、审批恢复与客户端的基础，改造会放大回归面；新增路径可灰度、可回退。
- 备选：在同步端点做内容协商 —— 拒绝，错误路径与幂等语义会变复杂。

### D2：SSE 事件形态与持久化边界

传输事件（不落库）：

- `meta`：`{run_id, session_id}`，首个数据事件，供前端在新会话首 token 前即可取消。
- `delta`：`{agent, text}`，助手文本增量。
- `tool_status`：`{agent, tool, phase: "start"|"end", ok?}`，由现有 `tool_call` / `tool_result` 事件映射而来。
- `approval`：`{run_id, status:"requires_approval", approval}`。
- `done`：`{run_id, session_id, status:"completed", reply, suggested_actions?}`。
- `error`：`{code, message}`。

`delta` 与 `tool_status` 只走连接，不写 `agent_events`；完整 `assistant_message` 仍在运行结束时持久化一次，与同步路径一致。每条 SSE 附带 `event:` 名称与 `data:` JSON；每 15s 发送 `: ping` 注释心跳；终止事件为 `done` 或 `error`，审批中断用 `approval` 终止。

- 理由：避免每个 token 一条数据库记录；事件回放接口语义不变。

### D3：请求内的执行模型

端点完成鉴权与参数校验后，由 `StreamingResponse` 生成器：

1. 用 `app.state.sessionmaker()` 打开独立 DB 会话，启动一个 `asyncio.Task` 执行抽出的 `_run_agent_turn(...)`（由现 `_handle_agent` 重构而来，同步端点复用同一函数）。
2. 通过 `asyncio.Queue` 接收两类消息：持久化事件（来自 `event_sink`）与 token 增量（来自 `token_sink`）。
3. 生成器循环消费队列并转成 SSE；同时用 `request.is_disconnected()` 或发送失败检测断连。
4. 运行结束后 `await` 任务拿到统一 run 结果，发送 `done`；断连或客户端取消时调用现有取消逻辑。

- 理由：请求依赖的 `AsyncSession` 生命周期与流不一致；独立会话让运行、持久化与响应解耦。队列天然支持心搏与断连检查。
- 备选：在生成器内直接 `await run(...)` —— 拒绝，无法在模型输出中途插入心跳/断连检测。
- 背压：队列 `await put`，客户端慢时自然减慢对模型流的消费，不丢 token；仅心跳不受影响。

### D4：模型网关的流式能力

在 `LLMGateway` 协议增加 `stream_chat(messages, tools, config) -> AsyncIterator[LLMStreamEvent]`，事件包含文本增量、工具调用增量、结束时的 usage/cost/latency。`LitellmGateway` 用 `acompletion(..., stream=True)`；`OpenAICompatibleGateway` 用 `chat.completions.create(..., stream=True)`；两者都在内部聚合 `tool_calls` 分片并在结束时产出与同步 `chat` 相同结构的 `LLMResponse`。

`LLMGatewayChatModel` 实现 `_astream`，产出 `ChatGenerationChunk` / `AIMessageChunk`；模型节点的 `model_node` 在有 `token_sink` 时改用 `model.astream(...)` 并累积分片，无 `token_sink` 时继续 `ainvoke`，因此同步路径与既有测试完全不变。

- 理由：保留 LangChain 消息转换与工具定义语义，避免模型节点直接依赖网关细节。
- 备选：模型节点直接调用 `gateway.stream_chat` —— 拒绝，会绕过 `to_openai_messages` 与既有 fake model 测试。
- 供应商兼容：优先请求 usage（OpenAI `stream_options.include_usage`）；供应商拒绝该选项时去掉后重试一次。

### D5：token/事件向编排子 agent 透传

`run()` 与 `run_orchestrated()` 增加可选 `token_sink` 参数；`orchestration.py` 中 `delegate` / `handoff` 调用子 `run_agent` 时 MUST 原样转发该参数（不能依赖 `ToolContext.extra`，因为 `child_ctx` 会新建 `extra`）。工具/审批事件继续走同一个 `event_sink`，因此子 agent 状态与审批天然进入同一流。

- 事件 `agent` 字段标记来源 agent，前端可据此归因；文本增量按产生顺序 interleave。

### D6：前端流式消费

- `web-console/src/api/agent.js` 新增 `streamAgentMessage(agent, sessionId, message, extra, { signal, onEvent })`：`fetch` + `AbortController`，按 `\n\n` 切分 SSE 帧，解析 `event:` 与 `data:`，忽略注释行。
- `useConversation` 增加流式分支：发送时乐观插入用户消息与一个 `streaming: true` 的助手占位消息；`delta` 追加文本；`tool_status` 更新 `activeTool`；`approval` 复用 `normalizeApproval`；`done` 走现有 `applyRunResult` / `refreshAfterRun` / `notifyRunCompleted`；`error` 展示错误并保留已输出文本。
- 首个 assistant 文本到达前若 HTTP 404 且存在本地 session id，沿用现有「清空并在不带 id 时重试一次」语义。
- 取消：用户点取消 → `AbortController.abort()` + 现有 `cancelAgentRun`；保留部分回复。
- `AgentChat.vue` 与 `ResumeView.vue` 共用 `useConversation`，只需新增工具状态提示与发送函数注入，resume 的 `onRunCompleted`（save_resume 事件同步）继续在 `done` 时触发。

### D7：代理与部署

- nginx 为流式路径增加精确/正则 location：`proxy_buffering off`、`proxy_read_timeout 3600s`、`proxy_send_timeout 3600s`、`proxy_http_version 1.1`，并保留既有鉴权头透传。
- 后端响应头加 `Cache-Control: no-cache`、`X-Accel-Buffering: no`、`Connection: keep-alive`。
- Vite 开发代理沿用现有 `/api` 规则；验证 `http-proxy` 默认透传 SSE（不压缩、不聚合）。

## Risks / Trade-offs

- [流式期间上游/客户端中断导致 run 悬挂] → `finally` 中统一 `run_store.finish`，断连视为取消；队列消费端异常也触发取消。
- [工具调用分片被误当文本显示] → 只把 `delta.content` 推给 `delta` 事件；`tool_call` 分片只做聚合，不输出文本。
- [planning 子 agent 输出交错难读] → 事件携带 `agent` 字段，前端按 agent 标注；子 agent 文本只在对应执行阶段出现。
- [某些供应商不支持 `stream_options` / usage] → 去掉不支持参数重试；用量缺失时至少记录耗时，行为与现网关一致。
- [同步与流式结果不一致] → 两条路径复用同一 `_run_agent_turn` 与持久化收尾逻辑；测试对同一 fake gateway 输出做对比。
- [客户端重连丢失增量] → 第一版不做断点续传；用户可刷新会话历史（完整消息已持久化），不影响正确性。
- [nginx/代理缓冲导致“假流式”] → 明确关闭 buffering，并在验收中观察首字时间与分帧到达。

## Migration Plan

1. 先上线后端（新端点 + 网关流式 + nginx），同步端点不变；旧前端行为不受影响。
2. 再上线前端改为调用流式端点；若出现回归，回退前端版本即可恢复同步行为。
3. 无需数据库迁移；不写新表/新列。
4. 保留同步端点至少一个发布周期，确认稳定后再评估是否下线。

## Open Questions

- 无。审批决策接口是否也改为流式，可在本变更稳定后单独评估。
