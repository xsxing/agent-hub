# Spec Delta

## MODIFIED Requirements

### Requirement: 统一 Agent API

系统 SHALL 提供 `/api/agents`、`/api/agents/{name}/chat`、消息历史、会话级模型配置、资源绑定、取消与事件回放端点，作为唯一的聊天/简历接口。聊天端点 MUST 返回统一 run 结果 `{run_id, session_id, status, reply?, approval?}`：`status=completed` 时带 `reply`；完成结果 MAY 携带可选 `suggested_actions`，其生成、超时或失败 MUST NOT 改变 `reply`、运行状态或错误契约；`status=requires_approval` 时带审批信息。旧 `/api/chat` 与 `/api/resume/chat` 兼容端点 MUST NOT 再提供；`/api/resume/list`、`/api/resume/{id}` 等简历 CRUD 保持不变。错误响应 MUST 遵循 `service-runtime` 的统一错误契约，状态码语义保持不变。

#### Scenario: 列出可用 agent

- **WHEN** 已登录用户请求 `GET /api/agents`
- **THEN** 返回启用 agent 的 name、title、description 与工具名，不返回系统提示词

#### Scenario: 统一聊天端点

- **WHEN** 客户端调用 `POST /api/agents/chat/chat`
- **THEN** 返回 `{run_id, session_id, status: "completed", reply}`，行为与旧聊天端点一致

#### Scenario: 统一简历端点

- **WHEN** 客户端调用 `POST /api/agents/resume/chat`
- **THEN** 返回带 `reply` 与 `suggested_actions` 的 completed 结果，简历工具循环行为不变

#### Scenario: 非简历 agent 完成结果携带话题推荐

- **WHEN** 非简历 agent 完成一轮成功回复
- **THEN** completed 结果包含 `suggested_actions`（可为空数组），推荐生成失败或超时不影响 `reply` 与 `status`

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
