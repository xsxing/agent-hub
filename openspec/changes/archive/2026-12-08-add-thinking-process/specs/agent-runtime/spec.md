# Spec Delta

## ADDED Requirements

### Requirement: 思考过程事件与结果

运行时 MUST 按运行累计模型返回的思考内容，并写入 `assistant_message` 事件与 run 结果。流式端点 MUST 额外推送 `reasoning` 事件（字段 `agent`、`text`），正常结束的 `done` MUST 携带完整 `reasoning`；同步端点 MUST 在 run 结果中返回同一内容。思考内容 MUST NOT 混入正文。

#### Scenario: 同步运行返回思考

- **WHEN** 同步运行使用的模型返回思考内容
- **THEN** run 结果的 `reasoning` 包含完整思考，`reply` 只包含正文

#### Scenario: 流式运行推送思考

- **WHEN** 流式运行收到思考增量
- **THEN** 客户端收到 `reasoning` 事件，正文增量仍通过 `delta` 推送，`done` 携带完整 `reasoning`

#### Scenario: 多轮工具调用

- **WHEN** 一次运行内模型多次返回思考
- **THEN** 运行时按发生顺序累计，结果与事件包含全部思考内容

#### Scenario: 编排合并

- **WHEN** 父 agent 或子 agent 返回思考内容
- **THEN** 最终 run 结果合并各自思考内容，不丢失任一方的非空内容

#### Scenario: 无思考内容

- **WHEN** 模型没有返回思考
- **THEN** `reasoning` 为空，正文、工具、用量与事件行为不变

### Requirement: 思考过程持久化与历史

助手消息 MUST 持久化思考内容，历史接口 MUST 返回该字段；同步与流式运行 MUST 产生相同的持久化结果。持久化与事件中 MUST 过滤令牌、API Key 与完整认证请求头。

#### Scenario: 历史恢复思考

- **WHEN** 重新打开一个包含思考内容的会话
- **THEN** 历史消息返回该助手消息的 `reasoning`

#### Scenario: 同步与流式一致

- **WHEN** 相同输入分别通过同步与流式端点运行
- **THEN** 两次产生的助手消息 `reasoning` 一致

#### Scenario: 凭据过滤

- **WHEN** 思考内容包含疑似 Bearer 令牌、API Key 或认证请求头
- **THEN** 持久化与事件 payload 中不出现这些凭据
