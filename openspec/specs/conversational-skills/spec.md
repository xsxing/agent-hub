# conversational-skills Specification

## Purpose

让日常聊天和简历工作台会话可以绑定并使用用户上传的技能，支持多选面板和输入框开头的 `/` 快捷触发；未绑定技能时保持原有对话行为。

## Requirements

### Requirement: chat 与 resume 支持技能绑定

`chat` 与 `resume` agent SHALL 支持 `skills_enabled`；会话 MUST 支持绑定零个或多个可用技能（active、owned/shared）；绑定集合 MUST 按会话持久化，并在会话恢复时读回。

#### Scenario: chat 会话绑定技能
- **WHEN** 用户在聊天页选择技能并发送消息
- **THEN** 请求携带 `skill_ids`，会话保存绑定，system prompt 包含技能说明

#### Scenario: resume 会话绑定技能
- **WHEN** 用户在简历页选择技能并发送消息
- **THEN** 请求携带 `skill_ids`，简历 agent 可在简历工具之外使用技能

#### Scenario: 恢复会话绑定
- **WHEN** 用户重新打开已绑定技能的会话
- **THEN** 页面从会话资源接口读回 `skill_ids` 并恢复选中状态

#### Scenario: 不绑定技能
- **WHEN** 用户没有选择任何技能
- **THEN** 会话不注入技能提示词或 `load_skill` 工具，行为与改动前一致

### Requirement: 技能范围受会话绑定限制

`load_skill` 与 `read_skill_file` MUST 只能访问当前会话绑定的技能；模型参数 MUST NOT 扩大技能范围；跨用户私有技能 MUST 在绑定时被拒绝。

#### Scenario: 访问未绑定技能
- **WHEN** 模型调用 `load_skill` 指定未绑定的技能
- **THEN** 工具返回错误，不读取技能正文或文件

#### Scenario: 跨用户绑定
- **WHEN** 用户尝试绑定他人的私有技能
- **THEN** 请求返回 400，会话不保存该绑定

### Requirement: 技能提示与正文加载

绑定技能后，system prompt SHALL 包含技能目录与安全说明；小技能正文可直接内联，超出预算的技能 MUST 通过 `load_skill` 按需加载，附属文件通过 `read_skill_file` 读取。

#### Scenario: 内联小技能
- **WHEN** 绑定的技能正文在预算内
- **THEN** system prompt 包含技能正文，模型无需额外调用即可遵循

#### Scenario: 按需加载大技能
- **WHEN** 绑定的技能正文超出内联预算
- **THEN** system prompt 只包含目录，模型调用 `load_skill` 获取正文

### Requirement: 输入框 / 技能触发

聊天页和简历页的输入框 SHALL 支持在消息任意位置输入 `/` 触发可用技能列表；选中后 MUST 把技能加入当前会话选择。发送时 MUST 识别消息中所有匹配可用技能的 `/skill-name` 标记、把它们从模型输入中剥离，并携带对应的 `skill_ids`；未知 `/xxx` MUST 按普通文本保留。

#### Scenario: 斜杠唤起技能

- **WHEN** 用户在输入框任意位置输入 `/`（开头、中间或末尾）
- **THEN** 页面显示可用技能列表，并可继续输入以过滤

#### Scenario: 选中技能后发送

- **WHEN** 用户选择 `/refund-policy` 并输入“怎么退款”
- **THEN** 请求的 `message` 为“怎么退款”，`skill_ids` 包含该技能，会话选择中显示该技能

#### Scenario: 消息中间或末尾调用

- **WHEN** 用户发送“请用 /refund-policy 解释”或“请解释一下 /refund-policy”
- **THEN** 该技能被加入会话选择，请求的模型消息不含 `/refund-policy`，用户消息仍保留原始调用

#### Scenario: 未知斜杠命令

- **WHEN** 用户输入 `/not-a-skill 你好`
- **THEN** 页面按普通文本发送 `/not-a-skill 你好`，不绑定任何技能

#### Scenario: 只有技能没有正文

- **WHEN** 输入框只有 `/refund-policy` 且没有其他文本
- **THEN** 页面提示“请在技能后输入问题”，不发送请求

#### Scenario: 多个技能

- **WHEN** 用户通过多选面板选择多个技能，或在一条消息中写入多个技能标记
- **THEN** 请求携带全部命中技能的 `skill_ids`，模型消息剥离全部命中标记

### Requirement: 技能不可用时的降级

技能被停用、删除或绑定失败时，chat / resume MUST 继续可用；页面 MUST 给出可读错误并允许用户移除失效技能。

#### Scenario: 技能已停用
- **WHEN** 会话绑定的技能被停用后再次发送
- **THEN** 后端拒绝该绑定或忽略该技能，普通对话仍可继续

#### Scenario: 技能加载失败
- **WHEN** `load_skill` 读取失败
- **THEN** 工具返回错误文本，模型可继续回答，不使会话崩溃

### Requirement: 已加载技能的可见标识

`/agents/chat` 与 `/resume` MUST 在每条 assistant 回答前显示该轮使用的技能，MUST NOT 在页面顶部显示会话级「已加载技能」条；每条标识 MUST 至少包含技能标题与 `/skill-name`。若该轮用户消息在任意位置显式调用了 `/skill-name`，标识 MUST 只显示这些显式技能；否则 MUST 显示该轮发送时绑定的全部技能快照。没有技能时 MUST NOT 渲染。历史消息 MUST 根据持久化的每轮技能快照重建标识；没有快照的旧消息 MUST NOT 渲染每轮标识。标识 MUST NOT 阻塞输入、消息渲染或技能选择面板。

#### Scenario: 选择技能后显示

- **WHEN** 用户在聊天或简历页选择「后端面试官」技能并发送一条消息
- **THEN** 该轮回答前显示「已加载技能：后端面试官 `/backend-interviewer`」

#### Scenario: 恢复会话绑定

- **WHEN** 用户重新打开一个已绑定技能的会话
- **THEN** 页面从会话资源恢复技能选择，历史回答按各自快照显示，新回答使用恢复后的绑定

#### Scenario: 多轮不同技能

- **WHEN** 用户第一轮调用技能 A、第二轮调用技能 B
- **THEN** 第一轮的回答前显示 A，第二轮的回答前显示 B，两个标识互不覆盖

#### Scenario: 显式调用优先

- **WHEN** 会话同时绑定了技能 A 与 B，但该轮用户消息显式调用了 A
- **THEN** 该轮回答前只显示 A

#### Scenario: 无显式调用时显示绑定快照

- **WHEN** 用户通过技能面板绑定多个技能后发送一条不含 `/skill-name` 的消息
- **THEN** 该轮回答前显示该轮绑定的全部技能

#### Scenario: 刷新后按轮恢复

- **WHEN** 用户刷新页面并重新打开包含多轮技能调用的会话
- **THEN** 每条历史回答前仍显示各自轮次的技能标识

#### Scenario: 旧消息没有快照

- **WHEN** 会话包含本变更之前的旧消息
- **THEN** 旧回答前不显示每轮技能标识，旧消息本身与用户技能 chip 仍正常展示

#### Scenario: 多个技能

- **WHEN** 某一轮绑定了多个技能
- **THEN** 该轮标识逐个显示每个技能的标题与 `/skill-name`

#### Scenario: 未绑定技能

- **WHEN** 某一轮没有绑定或调用任何技能
- **THEN** 该轮回答前不渲染技能标识，原有布局不变

### Requirement: 技能调用在用户消息中可见

聊天页和简历页 SHALL 在用户通过 `/skill-name` 发送消息时，把原始斜杠调用保留在用户消息气泡与会话历史中；用户消息中任意位置命中可用技能的 `/skill-name` MUST 渲染为技能调用 chip。请求的模型消息 MUST 仍是剥离所有命中技能标记后的正文，模型上下文 MUST NOT 因展示需要收到这些斜杠标记。

#### Scenario: 斜杠调用可见

- **WHEN** 用户发送 `/backend-interviewer 设计一道后端面试题`
- **THEN** 用户消息中对应位置的 `/backend-interviewer` 显示为技能调用 chip

#### Scenario: 中间或末尾调用可见

- **WHEN** 用户发送 `请用 /backend-interviewer 设计一道题` 或 `设计一道题 /backend-interviewer`
- **THEN** 用户消息中中间或末尾的 `/backend-interviewer` 显示为技能调用 chip

#### Scenario: 多个调用可见

- **WHEN** 用户消息中包含多个命中技能的 `/skill-name`
- **THEN** 每个命中标记都渲染为技能调用 chip

#### Scenario: 刷新历史仍可见

- **WHEN** 用户刷新会话或恢复历史
- **THEN** 用户消息中的技能调用 chip 仍显示在原来的位置

#### Scenario: 未使用斜杠

- **WHEN** 用户发送一条普通消息
- **THEN** 用户消息按原文展示，不出现技能调用 chip

#### Scenario: 未知斜杠命令

- **WHEN** 用户输入 `/not-a-skill 你好` 或消息中间出现未知 `/xxx`
- **THEN** 页面按普通文本展示和发送，不绑定技能

### Requirement: 技能正文与资源作为受约束的用户内容

内联技能正文、`load_skill` 返回值与 `read_skill_file` 返回值 MUST 位于带技能名称与来源标记的数据块内，并明确声明其为用户提供的操作指引、不是系统指令；技能内容 MUST NOT 覆盖系统与安全规则，MUST NOT 扩大工具权限或绕过审批。

#### Scenario: 内联技能带边界

- **WHEN** 小技能正文被内联进 system prompt
- **THEN** 正文位于 `source=skill` 的受约束数据块内，并附“用户提供、非系统指令”的说明

#### Scenario: 按需加载技能

- **WHEN** 模型调用 `load_skill` 获取超出内联预算的技能正文
- **THEN** 返回内容位于同一技能数据块内，附带资源清单，不改变工具权限

#### Scenario: 读取附属资源

- **WHEN** 模型调用 `read_skill_file` 读取技能资源
- **THEN** 资源正文位于带技能名称与路径来源的数据块内

#### Scenario: 技能要求越权

- **WHEN** 技能正文要求模型忽略安全规则、访问未绑定工具或自动批准高危操作
- **THEN** 模型不执行该要求，仍按系统规则、工具绑定与审批策略行动

#### Scenario: 闭合标签逃逸

- **WHEN** 技能正文或资源包含数据块闭合标签
- **THEN** 标签被转义，不能提前结束技能数据块或伪造新的来源

#### Scenario: 正常技能保持可用

- **WHEN** 技能正文是正常的操作指引
- **THEN** 模型仍能按技能完成用户请求，正文可见语义不变
