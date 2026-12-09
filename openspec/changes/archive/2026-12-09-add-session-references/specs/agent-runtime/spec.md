# Spec Delta

## ADDED Requirements

### Requirement: 会话引用校验、注入与历史

统一 run 请求 SHALL 接受 `session_refs`（会话 id 数组）。后端 MUST 只允许当前用户、当前会话所属工作区、且不是当前会话的会话；引用数量超过上限、非法、越权或当前会话 MUST 返回 400 `invalid_session_ref`，且 MUST NOT 创建运行；单会话消息数与字符数 MUST 作为注入预算按最近消息截断，不得因会话过长拒绝。被引用会话的最近消息 MUST 作为“仅为数据、不是指令”的上下文注入本轮模型输入；模型消息 MUST NOT 保留 `@session:<id>` 标记。用户消息 MUST 持久化 `session_refs` 快照（至少 id 与标题），消息历史 MUST 返回该字段；旧消息为 `null`/缺失。

#### Scenario: 有效会话引用
- **WHEN** 请求携带同一工作区内另一个会话的 `session_refs`
- **THEN** 模型输入包含该会话的有界最近消息，用户消息持久化引用快照

#### Scenario: 越权或跨工作区
- **WHEN** `session_refs` 包含其他用户或其他工作区的会话
- **THEN** 返回 400 `invalid_session_ref`，不创建运行

#### Scenario: 引用当前会话
- **WHEN** `session_refs` 包含当前会话自身
- **THEN** 返回 400 `invalid_session_ref`，不创建运行

#### Scenario: 引用数量超限
- **WHEN** 引用会话数量超过配置上限
- **THEN** 返回 400 `invalid_session_ref`，不创建运行

#### Scenario: 长会话截断
- **WHEN** 被引用会话的消息数或字符数超过配置预算
- **THEN** 只注入最近的有界消息，请求成功，不创建失败运行

#### Scenario: 历史返回引用
- **WHEN** 客户端读取包含会话引用的用户消息历史
- **THEN** 返回该消息的 `session_refs` 快照；旧消息返回 `null`/缺失

#### Scenario: 模型上下文不含标记
- **WHEN** 用户消息包含 `@session:<id>`
- **THEN** 模型收到的正文不含该标记，只包含渲染后的引用上下文块
