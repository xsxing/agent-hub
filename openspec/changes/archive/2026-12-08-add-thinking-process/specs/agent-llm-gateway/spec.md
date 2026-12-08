# Spec Delta

## ADDED Requirements

### Requirement: 思考内容解析与流式输出

网关 MUST 从供应商响应与流式分片中提取思考内容，至少兼容 `reasoning_content` 与 `reasoning` 字段，并放入 `LLMResponse.reasoning` / `LLMStreamEvent.reasoning`。思考内容 MUST NOT 混入 `content`；供应商未返回思考内容时 MUST 为空，而不是报错或伪造。

#### Scenario: 非流式思考内容

- **WHEN** 响应 message 包含 `reasoning_content` 或 `reasoning`
- **THEN** `LLMResponse.reasoning` 返回该文本，`content` 只包含最终正文

#### Scenario: 流式思考内容

- **WHEN** 流式分片的 delta 包含思考内容
- **THEN** 网关先产出只带 `reasoning` 的事件，再产出正文 `text` 事件；结束响应包含完整 `reasoning`

#### Scenario: 思考与正文分离

- **WHEN** 同一分片同时包含思考与正文
- **THEN** 二者分别进入 `reasoning` 与 `text`，客户端不会在正文里看到思考内容

#### Scenario: 未返回思考内容

- **WHEN** 响应与分片都没有思考字段
- **THEN** `reasoning` 为空，正文、工具调用与用量解析保持原行为
