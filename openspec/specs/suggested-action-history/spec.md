# suggested-action-history Specification

## Purpose

让 assistant 消息的建议动作在刷新页面、切换会话或回退 checkpoint 后仍能恢复，用户不会因为重新加载而失去刚看到的可点击后续动作。

## Requirements

### Requirement: 建议动作随 assistant 消息持久化

完成的 assistant 消息 MUST 持久化该轮 `suggested_actions`（数组，元素形状 `{action, label, message}`，无建议时为空数组）；生成规则与实时响应 MUST 保持不变；取消、错误或未产生 assistant 消息的运行 MUST NOT 写入建议动作。旧消息可以没有该字段。

#### Scenario: 正常完成保存建议
- **WHEN** 一轮运行以 completed 结束并产生 assistant 消息，且该轮生成了建议动作
- **THEN** 该 assistant 消息持久化对应的 `suggested_actions`

#### Scenario: 无建议保存空数组
- **WHEN** 一轮 completed 运行没有生成建议动作
- **THEN** assistant 消息的 `suggested_actions` 为空数组，实时响应同样为空数组

#### Scenario: 取消或错误不保存
- **WHEN** 运行以取消、错误或其他非 completed 状态结束
- **THEN** 不写入建议动作，历史中该消息的字段为 `null`/缺失

#### Scenario: 旧消息没有字段
- **WHEN** 读取本变更之前的 assistant 消息
- **THEN** `suggested_actions` 缺失或为 `null`，历史接口仍正常返回

### Requirement: 历史接口返回并恢复建议动作

消息历史接口 MUST 返回每条消息的 `suggested_actions`（无则 `null`/缺失）；前端打开会话、切换会话或回退 checkpoint 后 MUST 从最近一条 assistant 消息恢复建议按钮。最近一条不是 assistant 消息、建议为空或形状不符时 MUST 不显示且不报错；用户新发送任意消息后 MUST 清除按钮。

#### Scenario: 刷新后恢复
- **WHEN** 用户刷新一个最近一条 assistant 消息带建议动作的会话
- **THEN** 输入框上方重新显示该消息的 `suggested_actions` 按钮

#### Scenario: 切换会话恢复
- **WHEN** 用户从其他会话切换回该会话
- **THEN** 同样恢复最近一条 assistant 消息的建议动作

#### Scenario: 回退 checkpoint 恢复
- **WHEN** 用户回退到包含 assistant 建议动作的 checkpoint
- **THEN** 重新加载的历史按最近一条 assistant 消息恢复按钮

#### Scenario: 最近一条是用户消息
- **WHEN** 会话历史最后一条是用户消息（例如等待审批）
- **THEN** 不显示建议按钮，原有布局不变

#### Scenario: 形状不符
- **WHEN** 历史中的 `suggested_actions` 不是数组或元素缺 `label`/`message`
- **THEN** 界面不渲染按钮、不报错，对话功能不受影响

#### Scenario: 新发送清除
- **WHEN** 建议按钮仍在时用户发送了一条新消息
- **THEN** 旧按钮被清除，新回复完成后按新结果恢复

### Requirement: 实时与历史一致

completed 响应中的 `suggested_actions` 与随后历史返回的该 assistant 消息建议动作 MUST 一致；历史恢复 MUST NOT 额外调用模型或改变生成规则。

#### Scenario: 实时与刷新一致
- **WHEN** 用户完成一轮带建议动作的回复后刷新页面
- **THEN** 刷新后恢复的按钮与刷新前实时显示的按钮内容和顺序一致

#### Scenario: 无额外模型调用
- **WHEN** 前端打开或刷新历史会话
- **THEN** 只读取已持久化的建议动作，不触发新的推荐模型调用
