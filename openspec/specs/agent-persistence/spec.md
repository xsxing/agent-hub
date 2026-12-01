# agent-persistence Specification

## Purpose

定义 agent 运行与事件的持久化契约：运行生命周期、完整事件流、可替换的 FileStore、会话回放与取消、保留清理，以及在多 worker 部署下保持单会话互斥与事件顺序一致。

## Requirements

### Requirement: 运行生命周期

系统 MUST 为每次 agent 运行创建一条运行记录，状态至少包含 `running`、`completed`、`loop_cap`、`cancelled`、`error`；记录 MUST 含会话、agent、开始/结束时间与用量摘要，运行结束时 MUST 转为终态。

#### Scenario: 正常运行结束
- **WHEN** 一次运行完成且模型不再要求工具
- **THEN** 运行记录转为 `completed`，写入结束时间与用量摘要

#### Scenario: 运行异常
- **WHEN** 模型或工具调用抛出不可恢复错误
- **THEN** 运行记录转为 `error`，保留已写入的事件，不丢失用户消息

#### Scenario: 达到循环上限
- **WHEN** 运行时达到最大工具循环次数
- **THEN** 运行记录转为 `loop_cap`，返回固定提示

### Requirement: 单会话运行互斥跨 worker 生效

持久化层 MUST 保证同一会话最多一条 `running` 记录；该约束 MUST 在数据库层实现，使多个 gunicorn worker 同时收到同一会话请求时只有一个能开始运行，其余返回 409。

#### Scenario: 两个 worker 竞争
- **WHEN** 两个 worker 同时为同一会话创建运行记录
- **THEN** 数据库唯一约束只允许一个成功，另一个收到冲突并返回 409 `session_busy`

#### Scenario: 运行结束释放
- **WHEN** 运行进入任一终态
- **THEN** 新的运行记录可以再次创建，不会被历史记录阻塞

### Requirement: 完整事件流

系统 MUST 持久化 user_message、assistant_message、tool_call、tool_result、error、finish、handoff 事件；事件 MUST 按全局递增 id 排序，并 MUST 支持按会话分页读取（`after_id` + `limit`）；事件 MUST NOT 包含令牌、API Key 或认证请求头。

#### Scenario: 按序读取事件
- **WHEN** 客户端请求会话事件并指定 `after_id`
- **THEN** 系统按 id 升序返回该 id 之后的事件，最多 `limit` 条

#### Scenario: 分页不丢事件
- **WHEN** 一次运行产生的事件超过单页上限
- **THEN** 客户端可用最后一页的 id 继续读取，直到拿到全部事件

#### Scenario: 非本人读取事件
- **WHEN** 用户请求他人的会话事件
- **THEN** 返回 404，不泄漏会话是否存在

### Requirement: FileStore 抽象

系统 SHALL 提供统一 FileStore 协议（read/write/list/delete/exists），至少包含数据库实现与本地文件实现；默认 MUST 使用数据库实现以适配多 worker；FileStore MUST 按会话隔离，不得跨会话读取或写入。

#### Scenario: 数据库实现跨 worker 一致
- **WHEN** 运行在 A worker 写入文件，随后请求被 B worker 处理
- **THEN** B worker 能读取到该文件，内容与写入一致

#### Scenario: 跨会话访问
- **WHEN** 会话 A 尝试读取会话 B 的文件路径
- **THEN** FileStore 拒绝该访问，返回不存在或错误，不暴露 B 的内容

#### Scenario: 本地实现仅用于开发
- **WHEN** 部署配置选择本地文件实现
- **THEN** 系统明确要求单 worker 或共享卷，文档与启动检查提示该限制

### Requirement: 会话恢复与回放

系统 SHALL 支持按会话读取完整事件并用于回放；模型上下文 MUST 默认从 `messages` 中的 user/assistant 历史重建，MUST NOT 默认把全部工具事件塞回上下文；事件回放不得改变已有 `messages`。

#### Scenario: 回放只读
- **WHEN** 客户端读取事件回放
- **THEN** 系统不修改消息、运行或文件记录

#### Scenario: 上下文有界
- **WHEN** 会话累积了超过历史窗口的消息与事件
- **THEN** 新运行只使用最近 N 条 user/assistant 消息构造上下文，事件仅用于审计/回放

### Requirement: 取消状态持久化

取消请求 MUST 持久化为运行记录的取消标记；运行循环 MUST 通过读取该标记判断是否停止；取消结束后运行记录 MUST 为 `cancelled`，并保留取消前已产生的事件与部分回复。

#### Scenario: 跨 worker 取消
- **WHEN** 取消请求由与运行不同的 worker 处理
- **THEN** 运行中的 worker 在下一次检查点读到取消标记并停止

#### Scenario: 重复取消
- **WHEN** 对已结束或已取消的运行再次发送取消
- **THEN** 系统返回幂等结果，不修改终态记录

### Requirement: 消息视图与旧接口兼容

运行持久化 MUST 继续维护 `messages` 中的 user/assistant 视图：用户消息在调用模型前写入，assistant 消息在运行成功、达到上限或取消且有非空回复时写入；运行出错时只保留用户消息，行为与改造前一致。

#### Scenario: 成功运行写两条
- **WHEN** 一次运行正常完成
- **THEN** `messages` 中新增本次 user 与 assistant 各一条，旧历史接口返回形状不变

#### Scenario: 失败运行只留用户消息
- **WHEN** 模型调用在产生回复前失败
- **THEN** `messages` 中只保留本次用户消息，不写入空的 assistant 消息

### Requirement: 保留与清理

系统 SHALL 支持可配置的保留天数，并提供清理命令删除过期的事件、运行记录、FileStore 文件与过期会话数据；清理 MUST NOT 删除仍存在的用户工作区及其文件，MUST 只删除过期数据，不得影响未过期会话。已删除工作区的残留 MAY 被清理。

#### Scenario: 清理过期数据
- **WHEN** 管理员按保留天数运行清理命令
- **THEN** 超过保留期的运行、事件、FileStore 文件与过期会话数据被删除，仍存在的用户工作区及其文件保留，未过期会话保持不变

#### Scenario: 保留期未到
- **WHEN** 数据仍在保留期内
- **THEN** 清理命令不删除它们
