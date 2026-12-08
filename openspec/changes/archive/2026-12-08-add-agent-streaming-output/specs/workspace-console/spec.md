# Spec Delta

## ADDED Requirements

### Requirement: 聊天与简历增量渲染
`/agents/chat` 与 `/resume` SHALL 通过流式端点发送消息，并在运行过程中逐段渲染助手文本；等待首个增量、空回复、Markdown 渲染与自动滚动 MUST 与非流式体验一致。运行完成时 MUST 展示最终 `reply` 与 `suggested_actions`，并刷新会话列表、checkpoint 与上下文用量。

#### Scenario: 增量可见
- **WHEN** 客户端收到 `delta` 事件
- **THEN** 助手气泡文本随增量增长，用户无需等待运行结束即可阅读

#### Scenario: 完成后一致
- **WHEN** 客户端收到 `done` 事件
- **THEN** 气泡内容与 `done.reply` 一致，建议操作、会话标题与上下文用量按既有逻辑刷新

#### Scenario: 流失败
- **WHEN** 流以 `error` 事件结束或连接异常中断
- **THEN** 页面展示可读错误，已产生的部分回复保留，用户消息不丢失

#### Scenario: 会话失效重试
- **WHEN** 流式请求因会话不存在返回 404 且存在本地会话 id
- **THEN** 客户端沿用现有语义清空本地会话并在不带 id 的情况下重试一次

### Requirement: 流式工具状态与审批
聊天与简历界面 SHALL 在工具执行期间展示轻量状态（工具名及开始/结束），并在工具结束、运行完成或出现审批时移除该状态。收到 `approval` 事件时 MUST 复用现有审批卡片，不得显示为已完成；用户取消运行时 MUST 中止事件流并调用现有取消接口，保留已产生的部分回复。

#### Scenario: 工具状态展示
- **WHEN** 客户端收到 `tool_status` 开始事件
- **THEN** 界面显示正在执行的工具名；收到对应结束事件后移除或标记完成

#### Scenario: 审批卡片
- **WHEN** 流式运行因审批而中断
- **THEN** 界面显示既有审批卡片，且不展示“已完成”状态

#### Scenario: 取消运行
- **WHEN** 用户在流式输出过程中取消
- **THEN** 客户端中止事件流、调用取消接口，并保留已渲染的部分回复
