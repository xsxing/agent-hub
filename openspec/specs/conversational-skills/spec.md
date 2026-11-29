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

聊天页和简历页的输入框 SHALL 支持在开头输入 `/` 触发可用技能列表；选中后 MUST 把技能加入当前会话选择，并在发送时剥离 `/skill-name` 前缀、携带对应 `skill_ids`。

#### Scenario: 斜杠唤起技能
- **WHEN** 用户在空输入框输入 `/`
- **THEN** 页面显示可用技能列表，并可继续输入以过滤

#### Scenario: 选中技能后发送
- **WHEN** 用户选择 `/refund-policy` 并输入“怎么退款”
- **THEN** 请求的 `message` 为“怎么退款”，`skill_ids` 包含该技能，会话选择中显示该技能

#### Scenario: 未知斜杠命令
- **WHEN** 用户输入 `/not-a-skill 你好`
- **THEN** 页面按普通文本发送 `/not-a-skill 你好`，不绑定任何技能

#### Scenario: 只有技能没有正文
- **WHEN** 输入框只有 `/refund-policy` 且没有其他文本
- **THEN** 页面提示“请在技能后输入问题”，不发送请求

#### Scenario: 多个技能
- **WHEN** 用户通过多选面板选择多个技能
- **THEN** 请求携带全部 `skill_ids`，`/` 只用于快速添加其中一个

### Requirement: 技能不可用时的降级

技能被停用、删除或绑定失败时，chat / resume MUST 继续可用；页面 MUST 给出可读错误并允许用户移除失效技能。

#### Scenario: 技能已停用
- **WHEN** 会话绑定的技能被停用后再次发送
- **THEN** 后端拒绝该绑定或忽略该技能，普通对话仍可继续

#### Scenario: 技能加载失败
- **WHEN** `load_skill` 读取失败
- **THEN** 工具返回错误文本，模型可继续回答，不使会话崩溃
