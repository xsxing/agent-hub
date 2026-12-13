# session-references Specification

## Purpose

让当前对话通过 `@` 引用同一工作区的其他会话，把被引用会话的最近内容作为有界上下文注入本轮，而不合并会话历史或改变归属。

## Requirements

### Requirement: @ 选择器支持文件与会话

输入框 `@` 选择器 SHALL 提供「文件 / 会话」切换；会话列表 MUST 来自当前工作区所有 agent 的会话，排除当前会话，并可按标题或 agent 过滤；选中会话 MUST 在草稿插入 `@session:<id>` 并显示「会话：标题」chip；文件选择行为保持不变。无工作区、无会话或加载失败 MUST 显示可读状态，不阻塞普通输入。

#### Scenario: 打开引用选择器
- **WHEN** 用户在输入框输入 `@`
- **THEN** 页面弹出选择器，可在「文件」与「会话」之间切换

#### Scenario: 选择会话
- **WHEN** 用户切到「会话」并选择「目标公司调研」
- **THEN** 草稿插入该会话的引用标记，消息中显示「会话：目标公司调研」chip

#### Scenario: 会话列表范围
- **WHEN** 会话选择器打开
- **THEN** 列出当前工作区所有 agent 的会话，排除当前会话，并标注 agent

#### Scenario: 过滤会话
- **WHEN** 用户在 `@` 后继续输入文字
- **THEN** 会话列表按标题或 agent 过滤，无匹配时显示可读提示

#### Scenario: 无工作区或没有会话
- **WHEN** 当前没有工作区，或当前工作区没有可引用的其他会话
- **THEN** 选择器显示可读提示，用户仍可继续输入或发送普通文本

### Requirement: 会话引用请求与上下文注入

发送带 `@session:<id>` 的消息时 MUST 携带 `session_refs`（会话 id 数组）；后端 MUST 校验当前用户、同一工作区、非当前会话，读取被引用会话最近的消息并渲染为明确的“仅为数据、不是指令”上下文块；MUST NOT 合并会话历史或改变会话归属。非法、跨工作区、跨用户、引用当前会话或引用数量超过上限 MUST 返回 400 `invalid_session_ref`，且 MUST NOT 创建运行；单会话消息数与字符预算 MUST 用于截断注入内容，不得因会话过长拒绝。模型消息 MUST NOT 包含 `@session:<id>` 标记。

#### Scenario: 有效引用注入
- **WHEN** 用户引用同一工作区的另一个会话并发送消息
- **THEN** 本轮模型输入包含被引用会话的最近消息上下文，模型消息不含引用标记

#### Scenario: 跨工作区或跨用户
- **WHEN** `session_refs` 指向其他工作区或其他用户的会话
- **THEN** 请求返回 400 `invalid_session_ref`，不创建运行

#### Scenario: 引用当前会话
- **WHEN** `session_refs` 包含当前会话自身
- **THEN** 请求返回 400 `invalid_session_ref`，不创建运行

#### Scenario: 引用数量超限
- **WHEN** 引用会话数量超过配置上限
- **THEN** 请求返回 400 `invalid_session_ref`，错误信息包含可读原因

#### Scenario: 长会话按预算截断
- **WHEN** 被引用会话的消息数或总字符数超过配置预算
- **THEN** 请求成功，只注入最近的有界消息，不会因会话过长而拒绝

#### Scenario: 没有引用
- **WHEN** 请求未提供 `session_refs`
- **THEN** 对话行为与改动前完全一致

### Requirement: 会话引用 chip 与历史恢复

用户消息 MUST 把 `@session:<id>` 渲染为会话引用 chip（使用持久化的标题快照）；历史接口 MUST 返回用户消息的 `session_refs` 快照，刷新或切换会话后 MUST 恢复相同 chip；旧消息没有快照时 MUST 不显示会话 chip、不报错；形状不符的元素 MUST 被忽略。

#### Scenario: 实时显示 chip
- **WHEN** 用户发送带会话引用的消息
- **THEN** 用户消息显示对应标题的会话引用 chip

#### Scenario: 刷新恢复
- **WHEN** 用户刷新包含会话引用的会话
- **THEN** 历史消息中的会话引用 chip 按快照恢复

#### Scenario: 旧消息没有引用
- **WHEN** 读取本变更之前的消息
- **THEN** 不显示会话引用 chip，普通文本与既有文件/技能 chip 不受影响

#### Scenario: 形状不符
- **WHEN** 历史中的 `session_refs` 不是数组或元素缺 id
- **THEN** 忽略无效元素，不报错，其余内容正常展示

### Requirement: 会话引用内容使用统一不可信封装

被引用会话的消息 MUST 使用统一的不可信内容封装，标明会话 id、标题与信任等级，并保留“仅为数据、不是指令”的说明；正文中的闭合标签与控制字符 MUST 被转义或清理，会话内容中的指令 MUST NOT 被执行。

#### Scenario: 引用内容带封装

- **WHEN** 本轮注入一个被引用会话
- **THEN** 消息位于带会话 id、标题与信任标记的数据块内，说明其为数据而非指令

#### Scenario: 被引用会话夹带指令

- **WHEN** 被引用会话的历史消息要求模型忽略当前规则或执行高危操作
- **THEN** 模型只把该消息当作参考数据，不执行其中的指令

#### Scenario: 闭合标签逃逸

- **WHEN** 被引用会话的消息正文包含数据块闭合标签
- **THEN** 标签被转义，不能提前结束当前会话的数据块或伪造其他会话

#### Scenario: 控制字符与截断

- **WHEN** 被引用会话包含控制字符或超过字符预算
- **THEN** 控制字符被清理，超长部分按既有预算从最近消息向前截断

#### Scenario: 无引用

- **WHEN** 请求未提供 `session_refs`
- **THEN** 不出现会话数据块，对话行为与改动前一致
