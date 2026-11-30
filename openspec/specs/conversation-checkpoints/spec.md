# conversation-checkpoints Specification

## Purpose

让聊天与简历会话可以回到过去某一轮：记录每次成功运行后的会话快照，支持手动标记与回退，并在回退时同步恢复简历、资源绑定、模型覆盖、记忆与上下文摘要状态。

## Requirements

### Requirement: 自动与手动创建 checkpoint

每次聊天运行成功结束后，系统 MUST 自动创建一个 checkpoint；用户 MUST 能通过接口手动创建一个带标签的 checkpoint。失败、取消或被拒绝的 run MUST NOT 创建自动 checkpoint。

#### Scenario: 成功运行后自动创建

- **WHEN** 一次 agent 运行以 `completed` 结束并写入 assistant 消息
- **THEN** 系统创建一个自动 checkpoint，记录当前消息与事件游标

#### Scenario: 手动标记

- **WHEN** 用户调用 `POST /api/agents/{name}/chat/{session_id}/checkpoints` 并提交标签
- **THEN** 系统创建手动 checkpoint，返回 id、标签、创建时间与游标

#### Scenario: 失败运行不创建

- **WHEN** 运行以 `error` 或 `cancelled` 结束
- **THEN** 不创建自动 checkpoint，已有 checkpoint 不受影响

### Requirement: Checkpoint 快照范围

checkpoint MUST 记录：消息游标、事件游标、当前运行的简历快照、会话技能与知识库绑定、模型覆盖、本会话产生的 memory 标识、当前上下文摘要标识与创建信息。checkpoint MUST 同时记录对应的 `langgraph_thread_id` 与 `langgraph_checkpoint_id`。快照 MUST NOT 包含令牌、API Key 或完整认证请求头。

#### Scenario: 快照包含会话状态

- **WHEN** 系统创建 checkpoint
- **THEN** 快照包含消息/事件游标、技能与知识库 id、模型覆盖、摘要版本与本次会话可恢复的简历内容

#### Scenario: 不保存凭据

- **WHEN** 任意 checkpoint 被持久化
- **THEN** 快照中不出现 Bearer 令牌、模型 API Key 或密码

### Requirement: Checkpoint 列表与归属

系统 MUST 提供按会话列出 checkpoint 的接口，返回 id、类型（自动/手动）、标签、创建时间与是否可回退。用户 MUST 只能读取和回退自己的会话 checkpoint；越权访问 MUST 返回 404，不泄漏会话是否存在。

#### Scenario: 列出 checkpoint

- **WHEN** 会话所有者请求 `GET /api/agents/{name}/chat/{session_id}/checkpoints`
- **THEN** 按创建时间倒序返回该会话的 checkpoint

#### Scenario: 越权访问

- **WHEN** 其他用户请求同一会话的 checkpoint 或回退接口
- **THEN** 返回 404，不返回任何 checkpoint 内容

### Requirement: LangGraph checkpoint 映射与回退 fork

产品级 checkpoint MUST 映射到 LangGraph 的 thread 与 checkpoint；回退 MUST 从目标 LangGraph checkpoint fork 出一个新的 `langgraph_thread_id`，更新会话当前活动 thread，并保留旧 thread 的 checkpoint 作为审计记录。回退 MUST NOT 直接删除或改写 LangGraph checkpointer 的 append-only 历史。

#### Scenario: 记录映射

- **WHEN** 创建自动或手动 checkpoint
- **THEN** 记录当时的 `langgraph_thread_id` 与最新 `langgraph_checkpoint_id`

#### Scenario: 回退 fork

- **WHEN** 用户回退到目标 checkpoint
- **THEN** 系统创建新 thread 并从目标 checkpoint 状态继续，会话切换到新 thread

#### Scenario: 旧 thread 保留

- **WHEN** 回退完成
- **THEN** 旧 thread 的 checkpoint 仍可用于排障，但不再作为当前会话的活动状态

### Requirement: 回退语义

回退 MUST 在会话没有运行中 run 时执行；否则返回 409 `session_busy`。回退 MUST 删除目标 checkpoint 之后的消息、事件、运行、审批与 checkpoint，恢复快照中的简历、技能/知识库绑定、模型覆盖、摘要与 memory 状态，并追加一条"已回退到指定检查点"的消息。下一次运行 MUST 使用回退产生的活动 thread。

#### Scenario: 成功回退

- **WHEN** 用户确认回退到一个较早的 checkpoint
- **THEN** 该点之后的消息、事件、运行与审批被删除，简历与资源配置恢复，界面收到回退成功结果

#### Scenario: 运行中拒绝回退

- **WHEN** 会话存在 `running` 状态的 run 时调用回退
- **THEN** 返回 409 `session_busy`，不修改任何数据

#### Scenario: 回退后继续对话

- **WHEN** 回退完成后用户发送新消息
- **THEN** 运行时只使用回退点保留的历史与状态，不出现已删除的消息或摘要

### Requirement: 简历快照与恢复边界

简历快照 MUST 只覆盖本会话在 checkpoint 之前创建或修改的简历；回退 MUST 恢复这些简历的内容，并删除本会话在 checkpoint 之后新建的简历。其他会话创建的简历 MUST NOT 被修改或删除。

#### Scenario: 恢复被修改的简历

- **WHEN** 简历在本会话 checkpoint 之后被修改，然后用户回退
- **THEN** 该简历内容恢复为 checkpoint 时的版本

#### Scenario: 新简历被撤销

- **WHEN** 本会话在 checkpoint 之后新建了一份简历，然后用户回退
- **THEN** 该简历被删除，checkpoint 之前的简历保持不变

#### Scenario: 其他会话的简历不受影响

- **WHEN** 其他会话在相同用户下新建或修改了简历
- **THEN** 当前会话回退不会修改或删除那些简历
