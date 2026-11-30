# Spec Delta

## REMOVED Requirements

### Requirement: 统一 API 与旧端点兼容

**Reason**: 删除旧聊天/简历兼容端点与内部兼容层，降低双路径维护成本；统一 agent API 已覆盖相同能力。

**Migration**: 客户端从 `/api/chat`、`/api/resume/chat` 及对应 `messages` / `model-config` 子路径切换到 `/api/agents/{name}/chat/...`；`web-console` 已同步切换。

## ADDED Requirements

### Requirement: 统一 Agent API

系统 SHALL 提供 `/api/agents`、`/api/agents/{name}/chat`、消息历史、会话级模型配置、资源绑定、取消与事件回放端点，作为唯一的聊天/简历接口。旧 `/api/chat` 与 `/api/resume/chat` 兼容端点 MUST NOT 再提供；`/api/resume/list`、`/api/resume/{id}` 等简历 CRUD 保持不变。错误响应 MUST 遵循 `service-runtime` 的统一错误契约，状态码语义保持不变。

#### Scenario: 列出可用 agent

- **WHEN** 已登录用户请求 `GET /api/agents`
- **THEN** 返回启用 agent 的 name、title、description 与工具名，不返回系统提示词

#### Scenario: 统一聊天端点

- **WHEN** 客户端调用 `POST /api/agents/chat/chat`
- **THEN** 行为与旧 `/api/chat` 一致：无工具、多轮历史、返回 `{session_id, reply}`

#### Scenario: 统一简历端点

- **WHEN** 客户端调用 `POST /api/agents/resume/chat`
- **THEN** 行为与旧 `/api/resume/chat` 一致：带简历工具循环，并返回 `suggested_actions`

#### Scenario: 旧兼容端点已移除

- **WHEN** 客户端请求 `/api/chat`、`/api/resume/chat` 或它们的历史/模型配置子路径
- **THEN** 返回 404 或 405，不再提供兼容行为

#### Scenario: 会话种类与 agent 不匹配

- **WHEN** 客户端用 chat 端点访问一个 resume 会话，或反之
- **THEN** 返回 404，不区分"不存在"与"非本人"，避免泄漏会话归属

#### Scenario: 错误响应

- **WHEN** 统一 agent 端点因未认证、请求校验失败或业务错误而失败
- **THEN** 状态码语义与改造前一致，业务错误体为 `{"detail": {"code": "...", "message": "..."}}`，参数校验失败为 FastAPI 默认 422 结构
