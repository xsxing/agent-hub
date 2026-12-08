# Spec Delta

## ADDED Requirements

### Requirement: 输入框 @ 文件引用与展示

`/agents/chat` 与 `/resume` 的输入框 SHALL 支持 `@` 引用当前工作区文件：弹出可浏览目录、可按 `@` 后文字过滤的文件选择器；选中后 MUST 在草稿中插入 `@path`，发送时 MUST 携带对应 `file_refs`。用户消息与历史消息 MUST 把 `@path` 渲染为文件引用 chip。无工作区、空目录、加载失败时 MUST 显示可读状态；`@` 引用 MUST NOT 影响现有 `/` 技能触发。

#### Scenario: @ 打开文件选择器

- **WHEN** 用户在输入框输入 `@`
- **THEN** 页面弹出当前工作区文件选择器，显示目录与文件，并可按后续输入过滤

#### Scenario: 选择文件并发送

- **WHEN** 用户从选择器选中 `docs/spec.md` 并发送消息
- **THEN** 草稿包含 `@docs/spec.md`，请求携带 `file_refs=["docs/spec.md"]`

#### Scenario: 消息内文件引用

- **WHEN** 用户消息或历史消息包含 `@docs/spec.md`
- **THEN** 页面把它显示为文件引用 chip，而不是普通文本

#### Scenario: 简历页同样支持

- **WHEN** 用户在 `/resume` 输入 `@` 并选择文件
- **THEN** 简历页与聊天页行为一致

#### Scenario: 无工作区或读取失败

- **WHEN** 当前没有工作区，或文件列表/引用读取失败
- **THEN** 选择器显示可读提示，不阻塞用户继续输入或发送普通文本

#### Scenario: 与 / 技能共存

- **WHEN** 用户在输入框同时使用 `/skill-name` 和 `@file`
- **THEN** 技能绑定与文件引用都生效，互不覆盖
