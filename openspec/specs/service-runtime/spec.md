# service-runtime Specification

## Purpose

定义 Agent Hub 各 Python 服务共用的 HTTP 运行时契约：并发处理、请求级数据库会话、统一错误与鉴权响应，以及健康检查与 API 文档的暴露规则，使不同服务的对外行为保持一致。

## Requirements

### Requirement: 统一错误响应契约

服务在处理 REST 业务错误时 MUST 通过 FastAPI `HTTPException` 抛出，响应体为 `{"detail": {"code": "<稳定错误码>", "message": "<中文说明>"}}`；请求参数校验失败 MUST 保留 FastAPI 默认 422 `{"detail": [{"loc", "msg", "type"}]}`。已有能力规定的业务错误码与 HTTP 状态码 MUST 保持不变。错误响应与日志 MUST NOT 包含令牌、API Key、密码哈希或完整请求头。

#### Scenario: 未认证请求

- **WHEN** 请求缺少或携带无效的 `Authorization: Bearer <access_token>`
- **THEN** 返回 401，响应体为 `{"detail": {"code": "unauthorized", "message": "..."}}`，并带 `WWW-Authenticate: Bearer` 响应头

#### Scenario: 字段校验失败

- **WHEN** 请求体缺少必填字段、类型错误或查询参数越界
- **THEN** 返回 FastAPI 默认 422 `{"detail": [{"loc", "msg", "type"}]}`；能力规范明确要求 400 的端点 MUST 保持 400，并使用 `{"detail": {"code": "invalid_request", "message": "..."}}`

#### Scenario: 不泄漏凭据

- **WHEN** 任意错误被返回或写入日志
- **THEN** 响应与日志中不出现完整 Bearer 令牌、模型 API Key 或密码哈希

### Requirement: 异步并发处理

服务在单个进程内 MUST 能并发处理多个请求；数据库访问、上游 HTTP、模型调用与容器操作等 I/O 等待 MUST NOT 阻塞其他请求的处理。同步第三方客户端 MUST 在不阻塞事件循环的边界内执行。

#### Scenario: 慢请求不阻塞其他请求

- **WHEN** 一个请求正在等待慢速上游或数据库响应
- **THEN** 同一进程内的健康检查与普通请求仍能在正常时间内完成

#### Scenario: 客户端提前断开

- **WHEN** 客户端在响应完成前断开连接
- **THEN** 服务释放该请求占用的数据库会话与上游连接，不留下泄漏

### Requirement: 请求级数据库会话

每个请求 MUST 使用独立的数据库会话，并在请求结束后关闭；写操作失败 MUST 回滚，不得提交部分变更。不同请求 MUST NOT 共享可变的会话状态。

#### Scenario: 并发请求会话隔离

- **WHEN** 两个请求并发读写数据库
- **THEN** 各自只看到自己的事务状态，互不串话

#### Scenario: 异常回滚

- **WHEN** 请求处理过程中抛出未处理异常
- **THEN** 该请求产生的写操作全部回滚，其他请求不受影响

### Requirement: Bearer 鉴权依赖

需要登录的端点 MUST 校验 `Authorization: Bearer <access_token>`，并把解析出的用户身份注入请求上下文；缺失或无效令牌 MUST 返回 401 与 `WWW-Authenticate: Bearer`，且 MUST NOT 执行业务逻辑。鉴权失败与鉴权服务不可用 MUST 区分：后端鉴权服务故障 MUST 返回 502 语义，不得把用户当成未登录。

#### Scenario: 有效令牌

- **WHEN** 请求携带有效 access token
- **THEN** 业务处理器能取得用户 id、username 与 role

#### Scenario: 无效令牌

- **WHEN** 令牌过期、签名错误或格式不合法
- **THEN** 返回 401，且不调用模型、工具或业务数据库逻辑

#### Scenario: 鉴权服务不可用

- **WHEN** Hub Server 不可达或返回非 401 的异常状态
- **THEN** 返回 502 语义的鉴权服务不可用错误，而不是 401

### Requirement: 健康检查与 OpenAPI 文档

所有服务 MUST 提供 `GET /health`，返回 200 与 `{"status": "ok"}`，且不要求鉴权。面向浏览器或外部调用方的服务 MUST 暴露 OpenAPI 描述与交互式文档；仅内网使用的服务 MUST NOT 对外暴露文档路由。

#### Scenario: 健康检查

- **WHEN** 任意服务收到 `GET /health`
- **THEN** 返回 200 与 `{"status": "ok"}`，无需鉴权

#### Scenario: 对外服务暴露文档

- **WHEN** 请求 hub-server、tool-bridge 或 agent-runtime 的 `/openapi.json` 或 `/docs`
- **THEN** 返回有效的 OpenAPI 文档或可用的交互式文档页

#### Scenario: 内网服务不暴露文档

- **WHEN** 请求 sandbox 的 `/docs` 或 `/openapi.json`
- **THEN** 返回 404，不暴露内部接口契约

### Requirement: 启动自检

服务启动时 MUST 校验关键配置与数据库迁移状态；数据库未迁移、必填密钥缺失或长度不合规时 MUST 拒绝启动并输出可操作的中文错误，而不是带病运行。

#### Scenario: 数据库未迁移

- **WHEN** 服务启动时数据库缺少 `alembic_version` 表
- **THEN** 进程退出并提示先执行 Alembic 迁移

#### Scenario: 密钥不合规

- **WHEN** `JWT_SECRET` 存在但短于 32 字节
- **THEN** 进程退出并提示可用的密钥生成方式
