# Spec Delta

## ADDED Requirements

### Requirement: 流式运行端点
系统 SHALL 提供 `POST /api/agents/{agent_name}/chat/stream`，请求体与同步聊天端点相同，响应为 `text/event-stream` 的 SSE 流。鉴权、agent/会话校验、单会话互斥与错误响应 MUST 与同步端点一致；既有同步端点 `POST /api/agents/{agent_name}/chat` MUST 保持可用且行为不变。

#### Scenario: 正常建立流
- **WHEN** 已登录用户对合法 agent 与会话发起流式请求
- **THEN** 系统返回 200 与 `Content-Type: text/event-stream`，并开始执行该运行

#### Scenario: 统一错误
- **WHEN** 请求未认证、agent 不存在或会话不属于当前用户
- **THEN** 返回与同步端点相同的 401/404 结构化错误，不建立事件流、不调用模型

#### Scenario: 会话忙
- **WHEN** 同一会话已有运行中的 run 时再次发起流式请求
- **THEN** 返回 409 `session_busy`，不并发执行

### Requirement: 流式事件契约
流式端点 SHALL 以 SSE 推送 JSON 事件：`meta`（首个数据事件，携带 `run_id`、`session_id`）、`delta`（助手文本增量，字段 `text`）、`tool_status`（工具开始/结束，字段 `tool`、`phase` 与可选 `ok`）、`approval`（等待审批，携带 `run_id` 与 `approval`）、`done`（正常结束，携带与同步端点一致的 run 结果字段）、`error`（失败，携带稳定 `code` 与可读 `message`）。事件 MUST NOT 包含令牌、API Key 或认证请求头；正常结束的流 MUST 以 `done` 作为最后一个数据事件。

#### Scenario: 文本增量
- **WHEN** 模型在运行中产生文本
- **THEN** 客户端按产生顺序收到一个或多个 `delta`，其 `text` 拼接后与最终 `done.reply` 一致

#### Scenario: 工具状态
- **WHEN** 运行开始并结束一次工具调用
- **THEN** 客户端收到对应的 `tool_status` 开始与结束事件，`tool` 为工具名，结束事件标明是否成功

#### Scenario: 审批中断
- **WHEN** 工具调用需要用户审批
- **THEN** 流以 `approval` 事件结束，不再发送 `done`，客户端可沿用现有审批接口继续该运行

#### Scenario: 运行失败
- **WHEN** 模型调用或运行执行失败
- **THEN** 客户端收到 `error` 事件，且运行记录不保留为运行中状态

### Requirement: 流式运行与同步运行结果一致
流式运行 MUST 与同步运行产生相同的持久化结果：助手消息、事件记录、运行用量与状态、自动 checkpoint、会话标题与 memory 摄取。客户端断开连接 MUST 视为取消该运行，停止后续模型与工具调用，并保留已产生的部分回复。

#### Scenario: 持久化一致
- **WHEN** 相同输入分别通过同步端点与流式端点各运行一次
- **THEN** 两次运行产生的助手消息、会话用量与事件类型序列一致（传输层的 `delta`/`tool_status` 不计入事件记录）

#### Scenario: 客户端断开
- **WHEN** 流式连接在运行结束前关闭
- **THEN** 运行在下一个检查点停止，`stop_reason` 为 `cancelled`，不再执行后续工具

#### Scenario: planning 子 agent 透传
- **WHEN** planning 编排委派子 agent 执行任务
- **THEN** 子 agent 的文本增量、工具状态与审批事件通过同一响应流推送
