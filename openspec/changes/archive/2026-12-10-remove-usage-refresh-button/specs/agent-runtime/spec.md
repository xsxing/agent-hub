# Spec Delta

## MODIFIED Requirements

### Requirement: 流式事件契约

流式端点 SHALL 以 SSE 推送 JSON 事件：`meta`（首个数据事件，携带 `run_id`、`session_id`）、`delta`（助手文本增量，字段 `text`）、`tool_status`（工具开始/结束，字段 `tool`、`phase` 与可选 `ok`）、`usage`（每次模型调用结束后推送，携带与会话用量接口一致的累计字段）、`approval`（等待审批，携带 `run_id` 与 `approval`）、`done`（正常结束，携带与同步端点一致的 run 结果字段）、`error`（失败，携带稳定 `code` 与可读 `message`）。`usage` 属于传输层事件，MUST NOT 写入事件记录。事件 MUST NOT 包含令牌、API Key 或认证请求头；正常结束的流 MUST 以 `done` 作为最后一个数据事件。

#### Scenario: 文本增量
- **WHEN** 模型在运行中产生文本
- **THEN** 客户端按产生顺序收到一个或多个 `delta`，其 `text` 拼接后与最终 `done.reply` 一致

#### Scenario: 工具状态
- **WHEN** 运行开始并结束一次工具调用
- **THEN** 客户端收到对应的 `tool_status` 开始与结束事件，`tool` 为工具名，结束事件标明是否成功

#### Scenario: 模型调用后推送用量
- **WHEN** 流式运行中一次模型调用结束并产生用量
- **THEN** 客户端收到 `usage` 事件，字段与 `GET /api/agents/<name>/chat/<sid>/usage` 一致，数值为既有已完成运行累计加上本次运行截至目前，且该事件不写入事件记录

#### Scenario: 审批中断
- **WHEN** 工具调用需要用户审批
- **THEN** 流以 `approval` 事件结束，不再发送 `done`，客户端可沿用现有审批接口继续该运行

#### Scenario: 运行失败
- **WHEN** 模型调用或运行执行失败
- **THEN** 客户端收到 `error` 事件，且运行记录不保留为运行中状态

### Requirement: 流式运行与同步运行结果一致

流式运行 MUST 与同步运行产生相同的持久化结果：助手消息、事件记录、运行用量与状态、自动 checkpoint、会话标题与 memory 摄取。`usage` 为传输层事件，MUST NOT 计入事件记录。客户端断开连接 MUST 视为取消该运行，停止后续模型与工具调用，并保留已产生的部分回复。

#### Scenario: 持久化一致

- **WHEN** 相同输入分别通过同步端点与流式端点各运行一次
- **THEN** 两次运行产生的助手消息、会话用量与事件类型序列一致（传输层的 `delta`、`tool_status` 与 `usage` 不计入事件记录）

#### Scenario: 客户端断开

- **WHEN** 流式连接在运行结束前关闭
- **THEN** 运行在下一个检查点停止，`stop_reason` 为 `cancelled`，不再执行后续工具

#### Scenario: planning 子 agent 透传

- **WHEN** planning 编排委派子 agent 执行任务
- **THEN** 子 agent 的文本增量、工具状态、用量与审批事件通过同一响应流推送
