# Spec Delta

## ADDED Requirements

### Requirement: 思考过程展示

`/agents/chat` 与 `/resume` 的助手气泡 SHALL 在存在思考内容时展示可折叠的「思考过程」区块。流式运行中思考内容 MUST 增量更新；正文开始或运行完成后 MAY 自动收起，但 MUST 保持可展开。历史消息 MUST 展示已持久化的思考内容；没有思考内容时 MUST NOT 渲染该区块。思考区块 MUST NOT 阻塞正文、Markdown 渲染或输入。

#### Scenario: 流式展示思考

- **WHEN** 客户端收到 `reasoning` 事件
- **THEN** 助手气泡的思考区块增量显示文本，正文尚未开始时保持展开

#### Scenario: 完成后与历史展示

- **WHEN** 运行完成或重新打开已有会话
- **THEN** 思考区块可展开查看完整思考内容，默认收起或被用户手动展开

#### Scenario: 没有思考内容

- **WHEN** 模型未返回思考内容
- **THEN** 助手气泡不显示思考区块，布局与现有行为一致

#### Scenario: 简历页同样展示

- **WHEN** 用户在 `/resume` 的会话中收到思考内容
- **THEN** 简历页展示与聊天页一致的思考区块

#### Scenario: 取消运行保留部分思考

- **WHEN** 用户在流式运行中取消
- **THEN** 已收到的思考内容保留在气泡中，与已产生的部分正文一致
