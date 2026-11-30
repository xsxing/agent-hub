# agent-memory Specification

## Purpose

在与 AI 的长期交互中自动提炼稳定的用户偏好、事实与长期指令，按用户维度保存、去重、可管理，并在后续对话中按相关度注入，减少重复说明，同时保持用户对记忆的可见与可控。

## Requirements

### Requirement: 自动提炼与时机

每次成功 run 结束后，系统 MUST 异步从本次对话中提炼 0 到 3 条长期 memory；提炼 MUST 使用 LLM，失败 MUST 只记录日志、不影响聊天响应。用户关闭记忆或 `AGENT_MEMORY_ENABLED=false` 时 MUST NOT 提炼或注入。

#### Scenario: 成功对话后提炼

- **WHEN** 一次 run 以 `completed` 结束且记忆开关开启
- **THEN** 系统在后台提炼 memory，成功则落库并写入 `memory_updated` 事件

#### Scenario: 无价值内容不写入

- **WHEN** 本次对话没有出现稳定偏好、事实或长期指令
- **THEN** 不创建 memory，也不产生用户可见错误

#### Scenario: 提炼失败降级

- **WHEN** 提炼用的 LLM 调用失败或超时
- **THEN** 聊天结果不受影响，仅记录日志

### Requirement: Memory 内容、分类与去重

memory MUST 包含内容、类型（`preference` / `fact` / `instruction`）、来源会话与运行、置信度、状态与时间戳。系统 MUST 在写入前按规范化内容与语义相似度去重；已有相似 memory 时 MUST 更新而不是重复新增。

#### Scenario: 新增 memory

- **WHEN** 提炼出一条此前不存在的用户偏好
- **THEN** 创建一条 active memory，并记录来源会话与运行

#### Scenario: 相似 memory 去重

- **WHEN** 提炼出的内容与已有 memory 语义相似
- **THEN** 更新已有条目（内容、置信度、更新时间），不新增重复行

### Requirement: 用户级存储与开关

memory MUST 按用户隔离、跨会话与 agent 生效。系统 MUST 提供每用户记忆总开关；关闭后 MUST NOT 提炼新 memory，也 MUST NOT 注入任何 memory，但已有条目保留，用户可随时重新开启。

#### Scenario: 跨会话复用

- **WHEN** 用户在新会话中提出与已有偏好相关的问题
- **THEN** 系统可以读取该用户在其他会话中形成的 memory

#### Scenario: 用户关闭记忆

- **WHEN** 用户关闭自己的记忆开关
- **THEN** 后续运行既不提炼也不注入 memory

### Requirement: 运行时注入与 token 预算

每次 run 开始前，系统 MUST 按与当前用户消息的相关度与更新时间选取 active memory，并限制总注入 token 预算；注入内容 MUST 以清晰的 memory 区块加入系统提示词，且 MUST NOT 包含其他用户的 memory 或任何凭据。

#### Scenario: 相关记忆被注入

- **WHEN** 当前消息与若干 active memory 相关
- **THEN** 这些 memory 在预算内注入系统提示词，模型回复可体现该偏好

#### Scenario: 预算内截断

- **WHEN** 命中 memory 超过注入预算
- **THEN** 按相关度与更新时间截断，不超出预算

#### Scenario: 用户隔离

- **WHEN** 任意用户发起对话
- **THEN** 系统只读取该用户的 memory

### Requirement: 管理接口与页面

系统 MUST 提供当前用户 memory 的列表、筛选、手动新增、编辑、启用/停用与删除接口，并拒绝跨用户访问。前端 MUST 提供 Memory 管理页面，支持查看来源、编辑内容、停用与删除，并展示记忆总开关。

#### Scenario: 管理 memory

- **WHEN** 用户打开 Memory 页面
- **THEN** 可以看到自己的 memory，并执行编辑、停用或删除

#### Scenario: 越权访问

- **WHEN** 用户请求或修改他人的 memory
- **THEN** 返回 404，不泄漏条目是否存在

### Requirement: 删除与来源会话清理

用户删除 memory 后 MUST 立即停止注入；来源会话被删除时 memory MAY 保留，但 MUST 不再引用不存在的会话而导致查询失败。

#### Scenario: 删除后不再注入

- **WHEN** 用户删除一条 memory
- **THEN** 后续运行不再注入该条内容

#### Scenario: 来源会话删除

- **WHEN** memory 的来源会话被删除
- **THEN** memory 仍可读取，来源字段置空或保留可展示的弱引用，不影响查询
