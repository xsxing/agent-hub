# Spec Delta

## ADDED Requirements

### Requirement: 技能调用在用户消息中可见

聊天页和简历页 SHALL 在用户通过 `/skill-name` 发送消息时，把原始斜杠调用保留在用户消息气泡与会话历史中；请求的 `message` MUST 仍是剥离命令后的正文，模型上下文 MUST NOT 因展示需要收到该斜杠命令。

#### Scenario: 斜杠调用可见

- **WHEN** 用户输入 `/backend-interviewer 设计一道后端面试题` 并发送
- **THEN** 用户消息气泡显示 `/backend-interviewer` 技能调用 chip
- **AND** 刷新会话或恢复历史后仍显示该调用
- **AND** 模型收到的用户消息正文不含 `/backend-interviewer`

#### Scenario: 未使用斜杠

- **WHEN** 用户发送一条普通消息
- **THEN** 用户消息按原文展示，不出现技能调用 chip

#### Scenario: 未知斜杠命令

- **WHEN** 用户输入 `/not-a-skill 你好`
- **THEN** 页面按普通文本发送和展示，不绑定技能
