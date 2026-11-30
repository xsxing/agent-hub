# agent-graph-runtime Specification

## Purpose

用 LangGraph 的 StateGraph、Postgres checkpointer 与 interrupt/resume 作为 agent 运行的统一执行模型，在不改变对外聊天端点与工具契约的前提下，提供可暂停、可恢复、可持久化的图状态，并为 checkpoint、审批、memory 与上下文压缩提供基础。

## Requirements

### Requirement: LangGraph StateGraph 执行模型

所有 agent 运行 MUST 由 LangGraph `StateGraph` 驱动；图状态 MUST 至少包含消息、结构化摘要、注入的 memory、取消标记、审批上下文与运行元数据。新增 agent MUST 通过新增图配置/节点完成，不复制执行循环。

#### Scenario: 单 agent 运行

- **WHEN** 用户向 chat 或 resume agent 发送消息
- **THEN** 运行以对应 StateGraph 执行，最终回复与停止原因与迁移前一致

#### Scenario: 新增 agent 不复制循环

- **WHEN** 开发者注册新的 AgentSpec
- **THEN** 复用同一套图执行与工具/模型节点，只新增配置或专用节点

### Requirement: Postgres checkpointer 与 thread 映射

系统 MUST 使用 Postgres checkpointer 持久化图状态；每个会话 MUST 映射到一个 `langgraph_thread_id`，并在 `sessions` 中保存当前活动 thread。多 worker 部署下 MUST 能从数据库恢复同一 thread 的状态。

#### Scenario: 跨请求恢复

- **WHEN** 审批或中断后由另一个请求恢复运行
- **THEN** 任意 worker 都能从 Postgres checkpointer 读取同一 thread 状态并继续

#### Scenario: 会话与 thread 绑定

- **WHEN** 会话首次运行或回退后 fork
- **THEN** 会话记录当前活动 `langgraph_thread_id`，后续运行使用该 thread

### Requirement: 模型与工具节点适配

图节点 MUST 通过适配层调用现有 LLM gateway 与 `ResolvedTools.execute`，保留现有 auth/network/api 错误分类、工具 allow/deny、破坏性工具过滤、MCP/Tool Bridge 与工作区工具语义。

#### Scenario: 工具语义不变

- **WHEN** 图中执行任意工具
- **THEN** 工具发现、过滤、执行与错误观察形状与迁移前一致

#### Scenario: 模型错误映射不变

- **WHEN** 模型调用返回认证、网络或 API 错误
- **THEN** 图运行以对应错误结束，应用层仍映射为既有 401/502 语义

### Requirement: Interrupt 与恢复

需要用户审批时图 MUST 通过 `interrupt()` 暂停，而不是阻塞请求；聊天端点 MUST 返回统一的 run 结果 `{run_id, session_id, status: "requires_approval", approval}`；决策端点 MUST 使用 `Command(resume=...)` 恢复同一 thread，并返回同一结构（`status=completed` 时带 `reply`，或再次 `requires_approval`）。一次运行 MAY 多次中断。

#### Scenario: 暂停并返回审批

- **WHEN** 图在工具执行前调用 `interrupt()`
- **THEN** 响应包含 `run_id`、`session_id`、`status=requires_approval`、工具名与参数摘要，不执行该工具

#### Scenario: 恢复后继续

- **WHEN** 用户批准或拒绝后调用决策端点
- **THEN** 图从同一 checkpoint 恢复并继续，返回 `status=completed` 的最终回复或下一次 `requires_approval`

### Requirement: 事件映射与安全

图节点、模型与工具产生的事件 MUST 映射到现有 `agent_events` 类型，并补充审批、checkpoint、压缩与 memory 事件；事件顺序 MUST 可回放，且 MUST NOT 包含令牌、API Key 或完整认证请求头。

#### Scenario: 事件可回放

- **WHEN** 一次包含工具与审批的运行结束
- **THEN** 事件流按发生顺序包含用户消息、工具调用/结果、审批、assistant 消息与 finish

#### Scenario: 不泄漏凭据

- **WHEN** 图状态或事件被持久化
- **THEN** 不出现 Bearer 令牌、模型 API Key 或密码

### Requirement: 多 agent 编排保持契约

planning/executor、delegate、handoff、深度与调用预算 MUST 在 LangGraph 子图或节点中保持既有行为；事件 MUST 继续标注所属 agent 与父子运行关系。

#### Scenario: planning 工作流

- **WHEN** 用户请求 planning agent 完成多步任务
- **THEN** 规划与执行阶段的事件顺序、归属与最终回复与迁移前一致

#### Scenario: handoff 上限

- **WHEN** 一次运行内 handoff 次数超过上限
- **THEN** 图停止交接并返回可读提示，不再启动新 agent

### Requirement: 直接替换自研循环

系统 MUST 直接用 LangGraph 图替换自研 agent 循环，不提供 legacy 运行时开关或双路径回退；旧的 `framework/agent.py` 循环 MUST 在本次变更中删除。行为基线 MUST 通过测试覆盖 chat/resume/general/planning/executor、工具、事件、MCP、工作区与错误映射。

#### Scenario: 只保留 LangGraph 路径

- **WHEN** 任意 agent 运行
- **THEN** 执行路径只有 LangGraph 图，不存在可切换的 legacy 循环

#### Scenario: 行为基线

- **WHEN** 运行 chat/resume/general/planning/executor 的回归测试
- **THEN** 工具、事件、错误与既有行为一致，测试全绿

### Requirement: 图错误与取消

图执行异常 MUST 让运行记录进入 `error`，已产生事件与消息保留；取消 MUST 在图的下一个检查点停止，并结束待审批项。恢复已结束或不存在的中断 MUST 返回幂等或明确错误，不重复执行工具。

#### Scenario: 图异常

- **WHEN** 节点抛出未处理异常
- **THEN** 运行结束为 `error`，checkpoint 保留用于排障，用户消息不丢失

#### Scenario: 重复恢复

- **WHEN** 对已完成的中断重复调用决策端点
- **THEN** 返回当前状态，不重复执行工具
