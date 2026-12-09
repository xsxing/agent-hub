# Spec Delta

## REMOVED Requirements

### Requirement: 会话列表与工作区上下文的会话创建

**Reason**: 侧栏混合展示所选工作区内所有 agent 的会话，聊天、简历与其他 agent 的历史互相干扰；改为按当前页面 agent 隔离。

**Migration**: 由「按 agent 隔离的会话列表」替代；打开历史、新建会话与工作区归属行为保持不变；工作区级删除/移动仍使用完整会话列表，无数据迁移。

## ADDED Requirements

### Requirement: 按 agent 隔离的会话列表

侧栏 SHALL 默认只列出所选工作区中当前 agent 的会话（`/agents/{name}` 按该 agent，`/resume` 按 resume，其余 agent 同理），至少展示标题或首条用户消息摘要与更新时间；顶部 SHALL 提供「当前 agent / 全部」切换，切到「全部」时显示当前工作区所有 agent 的会话，并在会话项显示 agent 标识。默认视图 MUST NOT 显示其他 agent 的会话，也 MUST NOT 在会话项中重复展示当前 agent 标识。点击会话 MUST 打开其历史；新建会话 MUST 落在当前工作区，并在首次发送时携带 `workspace_id`。

#### Scenario: 只显示当前 agent

- **WHEN** 同一工作区存在 chat、resume 与通用 agent 的会话，用户打开 `/agents/chat`
- **THEN** 侧栏只显示 chat 会话，不显示 resume 或通用 agent 的会话

#### Scenario: 查看全部会话

- **WHEN** 用户在侧栏顶部切换到「全部」
- **THEN** 侧栏显示当前工作区所有 agent 的会话，并为每条会话显示 agent 标识

#### Scenario: 切回当前 agent

- **WHEN** 用户在「全部」视图切回「当前 agent」
- **THEN** 侧栏重新只显示当前 agent 的会话，agent 标识隐藏

#### Scenario: 打开历史会话

- **WHEN** 用户点击侧栏中的会话
- **THEN** 主区域加载该会话的完整历史

#### Scenario: 在当前工作区新建会话

- **WHEN** 用户在当前工作区点击新建会话并发送第一条消息
- **THEN** 新会话归属该工作区，并出现在当前 agent 的侧栏会话列表中

#### Scenario: 切换 agent 刷新列表

- **WHEN** 用户在聊天页切换 Agent 下拉选择
- **THEN** 侧栏立即改为新 agent 的会话列表，不保留上一个 agent 的会话项

#### Scenario: 其他 agent 的会话不出现

- **WHEN** 当前 agent 有历史会话，同时工作区中还有简历或通用 agent 的会话
- **THEN** 侧栏不显示其他 agent 的会话项，也不显示其 agent 徽标

#### Scenario: 当前 agent 无会话

- **WHEN** 所选工作区没有当前 agent 的会话，但存在其他 agent 的会话
- **THEN** 侧栏显示当前 agent 的空状态与新建会话入口，不借用其他 agent 的会话填充
