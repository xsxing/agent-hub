# Design

## Context

当前 `/usage` 只聚合已结束运行的 `agent_runs.metrics`，运行中的指标保存在图状态里、尚未落库；流式端点通过 `event_forward` 仅转发 `tool_call` / `tool_result`，模型节点在每次 LLM 调用后用 `_accumulate_message` 累计指标。前端只在会话加载、运行结束、审批决策与 checkpoint 恢复后重新拉取 `/usage`，手动刷新是唯一的非静默失败路径。动机见 `proposal.md`。

约束：token、缓存 token 与成本只有每次模型调用结束后才由供应商返回值确定；流式逐字阶段没有精确值；审批恢复走非流式接口，不在本次实时范围内。

## Goals / Non-Goals

**Goals:**

- 流式运行中每次模型调用结束后推送一次准确的会话累计用量。
- planning 委派 / handoff 的子 agent 用量计入同一条流。
- 面板去掉手动刷新与金额展示，只显示 token、缓存用量与缓存命中率。
- 后端不再计算或返回金额；`/usage` 的路径与 token/缓存/耗时字段保持不变。
- 不改变运行指标中 token/缓存/耗时字段的持久化与同步端点行为。

**Non-Goals:**

- 不做逐 token 的实时估算；单次模型调用期间数字不跳动。
- 不把 `usage` 事件写入事件记录或支持事件回放。
- 不把审批恢复改为流式，也不在审批恢复过程中实时推送用量。
- 不清洗历史 `agent_runs.metrics` 中已写入的金额键，也不做数据库 schema 迁移。
- 不持久化实时快照；运行中刷新页面只显示已完成运行的聚合值。

## Decisions

### D1：模型调用结束后按增量上报，而不是轮询或逐字估算

在模型节点每次 `_accumulate_message` 后计算本次调用的用量增量，通过新的 `usage_sink` 回调上报。相比让前端轮询 `/usage`：运行中指标尚未落库，轮询拿不到；相比逐字估算：成本和缓存无法准确，且需要额外解析。增量上报天然支持同一 agent 在一次运行中被多次调用，不需要按 agent 去重。

### D2：`usage_sink` 贯穿 `run` / `run_orchestrated`

`usage_sink(delta, agent_name)` 加到 `_GraphRuntime`、`_make_runtime`、`run` 与 `run_orchestrated` 的父、子、handoff 调用中。子 agent 的每次模型调用都上报自己的增量，SSE 层统一累加，因此 planning 的用量无需额外聚合逻辑。

### D3：SSE 层发送“绝对快照”，前端直接替换

`_sse_stream` 在 `run_ready` 时用 `RunStore.usage(session_id)` 读取一次基线（此时当前运行行已存在但指标为空，因此 `runs` 计数包含本次运行、token 为既有已完成运行值）。之后每个增量事件到达时：

1. 把增量累加到本地 `live` 累计值；
2. 合并基线 + `live`，重算缓存命中率；
3. 通过 `queue.put(("usage", snapshot))` 推送。

现有 SSE 循环对未识别事件名会原样 `_sse_event(kind, payload)` 输出，因此无需新增传输分支。发送绝对快照而不是让前端累加，可以避免前端需要保存基线、处理重复事件或重复计数。

### D4：`usage` 事件仅传输，不落库

`usage` 事件由 SSE 层直接入队，不经过 `EventStore` / `event_sink`。这样同步与流式运行的事件类型序列保持一致，也不会为每次模型调用写入冗余事件。`done` 后前端仍以 `/usage` 为准。

### D5：前端在终端事件上的刷新策略

- 收到 `usage`：`usage.value = normalizeUsage(data)`，直接替换快照。
- `completed`：`refreshAfterRun` 继续调用 `loadUsage()`，用 `/usage` 覆盖实时值。
- `requires_approval`：跳过 `loadUsage()`，保留最后一次实时快照；因为此时运行未结束，`/usage` 不含本次运行的指标，重新加载会把数字改小。审批决策完成后走 `completed` 分支重新加载。
- 取消 / 错误：不触发额外的用量重载，保留最后快照。

### D6：金额从网关到展示层整体移除

供应商单价不是固定值，继续维护价格表只会持续过期。删除 `LLMResponse` 与 `Usage` 的 `cost`/`cost_basis` 字段、网关中的 litellm 定价查询与成本计算、`llm_adapter` 写入 `response_metadata` 的 `gateway_cost`、运行指标中的金额字段，以及 `/usage` 聚合与响应、SSE 快照中的金额字段；前端同步删除金额与成本口径展示。历史 `agent_runs.metrics` 中的 `cost`/`cost_basis` 键保留在既有 JSON 里但不再读取，无需数据迁移。这样后端不再依赖任何单价表。

## Risks / Trade-offs

- **每次运行多一次基线读取**：`run_ready` 时读取一次 `RunStore.usage`，只增加一次轻量查询。
- **供应商不返回 usage**：增量可能只有耗时或为空，面板显示“未上报”或 0；这是供应商能力问题，不伪造数据。
- **实时快照不持久化**：运行中刷新页面会回到已完成运行的聚合值；属于可接受的展示限制。
- **审批中断的指标缺口**：中断期间 `/usage` 不含本次运行，依赖前端保留快照与完成后的重载；若前端状态被清空（切换会话），只能等运行完成后看到完整值。
- **事件帧数量**：每个模型调用最多一帧 `usage`，远低于 `delta` 帧数量，不影响流式性能。
- **历史金额数据残留**：旧运行指标里仍有 `cost`/`cost_basis`，新聚合会忽略它们；若未来需要彻底清理，另做数据迁移，不在本次范围。
- **金额字段删除是接口变更**：`/usage` 不再返回 `cost`/`cost_basis`，依赖这两个字段的外部调用方需要同步调整；仓库内前端与文档随本次一起更新。
