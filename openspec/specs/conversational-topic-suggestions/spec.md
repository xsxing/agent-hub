# conversational-topic-suggestions Specification

## Purpose

让非简历 agent 的普通对话在每轮成功回复后给出与本轮话题相关的可点击追问，用户无需自己想下一句，点击即可继续对话。

## Requirements

### Requirement: 非简历对话生成话题推荐

非简历 agent 的 `status=completed` 响应 SHALL 在可选字段 `suggested_actions` 中返回 0–3 个话题推荐；每项 MUST 为 `{action, label, message}`，`label` 是简短中文按钮文案，`message` 是可直接发送的完整中文问题；无推荐时 MUST 返回空数组，而不是缺失或 `null`。

#### Scenario: 正常回复产生推荐
- **WHEN** 非简历 agent 完成一轮回复且回复非空
- **THEN** `suggested_actions` 包含 1–3 个与本轮用户消息和助手回复相关的推荐，每个都有非空 `label` 与 `message`

#### Scenario: 模型输出无法解析
- **WHEN** 推荐模型返回的内容不是合法 JSON、缺少必要字段或没有有效项
- **THEN** `suggested_actions` 为空数组，助手回复与运行状态保持不变

#### Scenario: 生成超时或失败
- **WHEN** 推荐生成超过配置超时或模型调用出错
- **THEN** `suggested_actions` 为空数组，聊天响应仍成功返回，不向用户暴露错误

#### Scenario: 非成功运行不推荐
- **WHEN** 运行以 `error`、`cancelled` 或工具循环达到上限结束
- **THEN** 系统不调用推荐模型，`suggested_actions` 为空数组

### Requirement: 推荐内容与数量约束

推荐生成 MUST 只以本轮最新用户消息与助手回复为输入，MUST 使用中文，MUST 与本轮话题相关，MUST NOT 重复用户已经问过的问题；单次响应 MUST NOT 超过 `AGENT_TOPIC_SUGGESTIONS_MAX` 项。

#### Scenario: 保持话题相关
- **WHEN** 本轮在讨论某个具体主题
- **THEN** 推荐是围绕该主题的进一步追问，而不是无关的通用问题

#### Scenario: 超出数量上限
- **WHEN** 模型返回超过配置上限的有效推荐
- **THEN** 系统只保留前 `AGENT_TOPIC_SUGGESTIONS_MAX` 项

### Requirement: 简历对话保持规则推荐

简历 agent MUST 继续使用现有的规则推荐，MUST NOT 触发 AI 话题生成；其 `suggested_actions` 的生成时机与内容 MUST 与 `resume-suggested-actions` 规范保持一致。

#### Scenario: 简历不调用话题模型
- **WHEN** 简历 agent 完成一轮回复
- **THEN** 系统不调用 AI 话题推荐生成，返回的仍是简历规则推荐

#### Scenario: 规则推荐不变
- **WHEN** 简历回复包含简历正文、执行过 `save_resume` 或为普通问答
- **THEN** `suggested_actions` 与变更前完全一致

### Requirement: 普通对话前端渲染与点击

`/agents/{name}` 普通对话面板 MUST 在最近一条 completed 回复后，于输入框上方把非空的 `suggested_actions` 渲染为按钮；按钮文案 MUST 使用 `label`，点击 MUST 把 `message` 通过与手工输入相同的发送路径发出并清除按钮；用户发送任意新消息后 MUST 清除按钮；字段缺失、非数组或元素缺少 `label`/`message` 时 MUST 不渲染且不报错。

#### Scenario: 点击按钮即发送
- **WHEN** 用户点击话题推荐按钮
- **THEN** 该按钮的 `message` 作为用户消息发送并获得 agent 回复，按钮随后消失

#### Scenario: 新消息清除按钮
- **WHEN** 推荐按钮仍在时用户手工发送了一条消息
- **THEN** 旧按钮被清除，不与新发送混淆

#### Scenario: 形状不符不渲染
- **WHEN** 响应中的 `suggested_actions` 缺失、不是数组或元素缺 `label`/`message`
- **THEN** 界面不渲染按钮、不报错，对话功能不受影响

#### Scenario: 空推荐不渲染
- **WHEN** 响应中的 `suggested_actions` 为空数组
- **THEN** 输入框上方不出现任何按钮或占位
