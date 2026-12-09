# Spec Delta

## ADDED Requirements

### Requirement: 消息历史返回建议动作

聊天端点 SHALL 将 completed assistant 消息的 `suggested_actions` 持久化；消息历史接口 MUST 返回该字段，旧消息缺省为 `null`；持久化 MUST NOT 改变实时响应、建议生成规则、技能绑定或权限。

#### Scenario: 历史返回建议动作
- **WHEN** 客户端读取包含 assistant 建议动作的会话历史
- **THEN** assistant 消息返回其 `suggested_actions`，前端可据此恢复按钮

#### Scenario: 旧消息无建议动作
- **WHEN** 历史消息创建于本变更之前
- **THEN** `suggested_actions` 缺失或为 `null`，历史接口仍正常返回

#### Scenario: 实时响应不变
- **WHEN** 一轮 completed 运行返回 `suggested_actions`
- **THEN** 响应字段、生成规则与形状与变更前完全一致，持久化失败不得改变回复或状态
