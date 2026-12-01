# Spec Delta

## ADDED Requirements

### Requirement: 会话列表与元数据标题

`GET /api/workspaces/{id}/sessions` 与 `GET /api/agents/{name}/chat/{session_id}` MUST 优先返回会话已存标题；标题为空时 MUST 回退到首条用户消息的空白归一化截断，没有用户消息时返回“新会话”；标题更新 MUST 在下一次读取时可见，且 MUST NOT 改变会话的工作区归属。

#### Scenario: AI 标题
- **WHEN** 会话已有持久化的 AI 标题
- **THEN** 工作区会话列表与会话元数据返回该标题

#### Scenario: 无标题回退
- **WHEN** 会话没有持久化标题但存在用户消息
- **THEN** 返回首条用户消息经空白归一化后的截断文本

#### Scenario: 改名或移动后
- **WHEN** 用户重命名会话，或把会话移动到另一个工作区
- **THEN** 后续读取返回新标题，且会话的工作区归属与移动结果一致
