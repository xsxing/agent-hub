# Spec Delta

## MODIFIED Requirements

### Requirement: 运行过程产出结构化事件

运行时 MUST 为每次运行产出 `user_message`、`assistant_message`、`tool_call`、`tool_result`、`error`、`finish`、`handoff` 事件；涉及审批、checkpoint、压缩与记忆时 MUST 额外产出 `approval_requested`、`approval_resolved`、`checkpoint_created`、`context_compressed`、`memory_updated`。事件 MUST 包含会话、运行与 agent 标识，且 MUST NOT 包含令牌、API Key 或请求头等凭据。

#### Scenario: 事件顺序

- **WHEN** 一次运行执行了两次工具调用并正常结束
- **THEN** 事件按发生顺序包含用户消息、工具调用与结果、assistant 消息和 finish，且可通过事件存储按序读取

#### Scenario: 不泄漏凭据

- **WHEN** 运行时记录任意事件
- **THEN** 事件 payload 中不出现 Bearer 令牌、模型 API Key 或完整认证请求头

#### Scenario: 审批与状态事件

- **WHEN** 运行触发审批、生成 checkpoint、压缩上下文或更新 memory
- **THEN** 事件流中出现对应的新事件类型，且可通过事件接口按序读取

### Requirement: 单会话运行互斥

同一会话同一时刻 MUST 只允许一个运行中的 run；第二个请求 MUST 返回 409 `session_busy`，不得并发执行同一会话的工具循环。等待用户审批的 run 仍属于运行中， MUST 继续占用会话互斥。

#### Scenario: 并发发送

- **WHEN** 用户在同一会话的上一条消息尚未结束时再次发送消息
- **THEN** 第二个请求返回 409 且不调用模型；第一个请求继续并正常结束

#### Scenario: 审批等待期间仍互斥

- **WHEN** 一个 run 正在等待用户审批工具调用
- **THEN** 同一会话的新聊天请求仍返回 409 `session_busy`

### Requirement: 运行可取消

系统 SHALL 提供取消接口；运行中的循环 MUST 在每个模型调用或工具执行前检查取消标记，取消后 MUST 停止后续步骤并返回已产生的部分回复，`stop_reason` 为 `cancelled`。取消 MUST 同时结束该运行所有待审批项。

#### Scenario: 取消正在运行的任务

- **WHEN** 客户端对运行中的会话调用取消接口
- **THEN** 运行在下一个检查点停止，不再调用模型或工具；原请求返回部分回复和 `cancelled` 状态

#### Scenario: 取消已完成的任务

- **WHEN** 客户端对已结束的会话调用取消接口
- **THEN** 系统返回幂等结果，不报错、不改变已完成记录

#### Scenario: 取消等待审批的运行

- **WHEN** 运行暂停在待审批的工具调用上时客户端取消
- **THEN** 待审批项置为 `cancelled`，运行停止且不执行该工具

### Requirement: 统一 Agent API

系统 SHALL 提供 `/api/agents`、`/api/agents/{name}/chat`、消息历史、会话级模型配置、资源绑定、取消与事件回放端点，作为唯一的聊天/简历接口。聊天端点 MUST 返回统一 run 结果 `{run_id, session_id, status, reply?, approval?}`：`status=completed` 时带 `reply`，`status=requires_approval` 时带审批信息。旧 `/api/chat` 与 `/api/resume/chat` 兼容端点 MUST NOT 再提供；`/api/resume/list`、`/api/resume/{id}` 等简历 CRUD 保持不变。错误响应 MUST 遵循 `service-runtime` 的统一错误契约，状态码语义保持不变。

#### Scenario: 列出可用 agent

- **WHEN** 已登录用户请求 `GET /api/agents`
- **THEN** 返回启用 agent 的 name、title、description 与工具名，不返回系统提示词

#### Scenario: 统一聊天端点

- **WHEN** 客户端调用 `POST /api/agents/chat/chat`
- **THEN** 返回 `{run_id, session_id, status: "completed", reply}`，行为与旧聊天端点一致

#### Scenario: 统一简历端点

- **WHEN** 客户端调用 `POST /api/agents/resume/chat`
- **THEN** 返回带 `reply` 与 `suggested_actions` 的 completed 结果，简历工具循环行为不变

#### Scenario: 审批中断

- **WHEN** 聊天运行触发需要审批的工具调用
- **THEN** 返回 `{run_id, session_id, status: "requires_approval", approval}`，不返回最终 reply

#### Scenario: 旧兼容端点已移除

- **WHEN** 客户端请求 `/api/chat`、`/api/resume/chat` 或它们的历史/模型配置子路径
- **THEN** 返回 404 或 405，不再提供兼容行为

#### Scenario: 会话种类与 agent 不匹配

- **WHEN** 客户端用 chat 端点访问一个 resume 会话，或反之
- **THEN** 返回 404，不区分"不存在"与"非本人"，避免泄漏会话归属

#### Scenario: 错误响应

- **WHEN** 统一 agent 端点因未认证、请求校验失败或业务错误而失败
- **THEN** 状态码语义与改造前一致，业务错误体为 `{"detail": {"code": "...", "message": "..."}}`，参数校验失败为 FastAPI 默认 422 结构
