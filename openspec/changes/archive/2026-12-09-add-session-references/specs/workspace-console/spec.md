# Spec Delta

## REMOVED Requirements

### Requirement: 输入框 @ 文件引用与展示

**Reason**: `@` 选择器从仅文件扩展为「文件 / 会话」两类，原要求只描述文件引用，无法覆盖会话引用与统一选择器。

**Migration**: 由「输入框 @ 文件与会话引用」替代；文件选择、`@path` chip、简历页一致性与技能共存行为保持不变。

## ADDED Requirements

### Requirement: 输入框 @ 文件与会话引用

`/agents/chat` 与 `/resume` 的输入框 SHALL 支持 `@` 引用当前工作区文件或同一工作区的其他会话：选择器 MUST 提供「文件 / 会话」切换；文件选择 MUST 插入 `@path` 并携带 `file_refs`；会话选择 MUST 插入 `@session:<id>` 并携带 `session_refs`；用户消息与历史消息 MUST 把 `@path` 渲染为文件 chip、把 `@session:<id>` 渲染为会话 chip（标题来自持久化快照）。无工作区、空目录/无会话、加载失败时 MUST 显示可读状态；`@` 引用 MUST NOT 影响 `/` 技能触发。

#### Scenario: @ 打开引用选择器

- **WHEN** 用户在输入框输入 `@`
- **THEN** 页面弹出引用选择器，可在「文件」与「会话」之间切换

#### Scenario: 选择文件并发送

- **WHEN** 用户从选择器选中 `docs/spec.md` 并发送消息
- **THEN** 草稿包含 `@docs/spec.md`，请求携带 `file_refs=["docs/spec.md"]`

#### Scenario: 选择会话并发送

- **WHEN** 用户在「会话」中选择同一工作区的另一个会话并发送
- **THEN** 草稿包含该会话的 `@session:<id>` 标记，请求携带对应的 `session_refs`

#### Scenario: 消息内文件引用

- **WHEN** 用户消息或历史消息包含 `@docs/spec.md`
- **THEN** 页面把它显示为文件引用 chip，而不是普通文本

#### Scenario: 消息内会话引用

- **WHEN** 用户消息或历史消息包含 `@session:<id>`
- **THEN** 页面把它显示为「会话：标题」chip，标题来自该消息的持久化引用快照

#### Scenario: 会话列表排除当前会话

- **WHEN** 用户打开「会话」列表
- **THEN** 列出当前工作区所有 agent 的会话，但排除当前正在打开的会话

#### Scenario: 简历页同样支持

- **WHEN** 用户在 `/resume` 输入 `@` 并选择文件或会话
- **THEN** 简历页与聊天页行为一致

#### Scenario: 无工作区或读取失败

- **WHEN** 当前没有工作区，或文件/会话列表加载失败
- **THEN** 选择器显示可读提示，不阻塞用户继续输入或发送普通文本

#### Scenario: 与 / 技能共存

- **WHEN** 用户在输入框同时使用 `/skill-name` 和 `@` 引用
- **THEN** 技能绑定、文件引用与会话引用都生效，互不覆盖
