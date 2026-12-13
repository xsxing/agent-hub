# Spec Delta

## ADDED Requirements

### Requirement: 会话预创建

系统 SHALL 提供 `POST /api/agents/<name>/chat/sessions`，在指定或默认工作区创建一个空会话并返回 `{session_id, workspace_id, agent}`；该接口 MUST 校验 agent 存在、工作区属于当前用户，MUST NOT 创建消息或运行。空会话 MUST 正常出现在会话列表中，并可在首次发送后继续使用。

#### Scenario: 预创建会话

- **WHEN** 前端在没有当前会话时调用预创建接口
- **THEN** 返回新 `session_id`，会话归属指定/默认工作区，且没有消息或运行记录

#### Scenario: 工作区越权

- **WHEN** 请求指定其他用户的工作区
- **THEN** 返回 404，不创建会话

#### Scenario: 未知 agent

- **WHEN** 请求不存在的 agent
- **THEN** 返回 404，不创建会话

### Requirement: 粘贴附件的会话归属

统一 run 请求中的 `file_refs` 若包含 `pasted/` 路径，路径 MUST 位于 `pasted/<当前 session_id>/` 下；不匹配时 MUST 返回 400 `invalid_file_ref`，不注入内容、不创建运行。`pasted/` 以外的文件引用行为 MUST 保持不变。

#### Scenario: 当前会话附件

- **WHEN** 会话 A 发送 `file_refs=["pasted/<A>/粘贴的 Markdown (1).md"]`
- **THEN** 文件内容注入本轮模型上下文，消息仍持久化原始 `@path` 文本

#### Scenario: 其他会话附件

- **WHEN** 会话 B 发送 `file_refs=["pasted/<A>/粘贴的 Markdown (1).md"]`
- **THEN** 请求返回 400 `invalid_file_ref`，不返回文件内容、不创建运行

#### Scenario: 普通文件引用不变

- **WHEN** `file_refs` 只包含 `pasted/` 以外的普通工作区文件
- **THEN** 沿用原有文件引用校验与上下文注入行为

### Requirement: 草稿会话 id

统一 run 请求 SHALL 接受 `draft_session_id`。当 `session_id` 缺失时，后端 MUST 校验其为 UUID，并用该 id 创建会话（若已存在且属于同一用户/agent/工作区则复用）；MUST NOT 额外创建空会话。`file_refs` 中的 `pasted/<draft_session_id>/...` MUST 以该 id 作为作用域校验。

#### Scenario: 首次发送创建会话

- **WHEN** 新对话携带 `draft_session_id="<uuid>"` 与 `pasted/<uuid>/运维与配置.md` 发送
- **THEN** 会话以该 UUID 创建，附件注入成功，响应 `session_id` 等于该 UUID

#### Scenario: 非法草稿 id

- **WHEN** `draft_session_id` 不是 UUID
- **THEN** 请求返回 400 `invalid_session_id`，不创建会话

#### Scenario: 粘贴流程不预创建

- **WHEN** 客户端只上传 `pasted/<draft_session_id>/...` 但尚未发送消息
- **THEN** 不会因此创建空会话；会话只在首次发送时创建
