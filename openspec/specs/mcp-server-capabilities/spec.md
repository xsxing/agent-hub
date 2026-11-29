# mcp-server-capabilities Specification

## Purpose

为 `/mcp` 提供标准 MCP 服务端能力：工具、resources、prompts、进度通知与 SSE/Streamable HTTP 传输，同时保持现有 Bearer 鉴权和工具契约不变。

## Requirements

### Requirement: 支持 Streamable HTTP 与 SSE 传输

MCP 服务 SHALL 同时提供 Streamable HTTP（`/mcp`）与 SSE（`/sse` + `/messages/`）传输；两种传输 MUST 支持初始化、工具、resources、prompts 与进度通知。

#### Scenario: Streamable HTTP 初始化
- **WHEN** 客户端向 `/mcp` 发送合法 `initialize`
- **THEN** 返回协商后的协议版本、`serverInfo.name=hub-server` 与 tools/resources/prompts 能力声明

#### Scenario: SSE 长连接
- **WHEN** 客户端建立 `/sse` 连接并通过 `/messages/` 发送请求
- **THEN** 服务端在 SSE 流中推送对应的 JSON-RPC 响应与通知，连接保持

#### Scenario: 传输内容协商
- **WHEN** 客户端只接受 `text/event-stream` 或只接受 `application/json`
- **THEN** 服务端按对应内容类型返回，不返回不可解析的混合响应

### Requirement: 保留现有工具契约

现有 `tools/list` 与 `tools/call` 的工具名、参数 schema、结果文本和业务错误语义 MUST 保持不变；Tool Bridge 现有的 Streamable HTTP 客户端 MUST 无需修改即可继续调用。

#### Scenario: 工具列表
- **WHEN** 已认证客户端调用 `tools/list`
- **THEN** 返回当前 `hub_server.tools.TOOLS` 的完整工具定义

#### Scenario: 工具调用
- **WHEN** 客户端调用一个合法工具
- **THEN** 返回与改动前一致的文本结果；业务失败仍以 `isError=true` 返回

#### Scenario: Tool Bridge 兼容
- **WHEN** Tool Bridge 用现有 Streamable HTTP 客户端连接 `/mcp`
- **THEN** 工具发现与调用成功，不需要改变客户端配置

### Requirement: Resources 列表、模板与读取

MCP 服务 SHALL 提供 `resources/list`、`resources/templates/list` 与 `resources/read`；至少包含 `agent-hub://health`、`agent-hub://users/me`、`agent-hub://orders/{id}`、`agent-hub://resumes/{id}`。资源读取 MUST 校验当前用户归属，禁止跨用户读取。

#### Scenario: 列出资源
- **WHEN** 已认证客户端请求 `resources/list`
- **THEN** 返回当前用户可读的实例资源与 URI

#### Scenario: 读取当前用户资源
- **WHEN** 用户读取自己的订单或简历资源
- **THEN** 返回对应内容与 MIME 类型

#### Scenario: 跨用户资源
- **WHEN** 用户读取不存在或属于他人的订单/简历资源
- **THEN** 返回 MCP 错误或空内容，不泄漏资源内容

#### Scenario: 健康资源
- **WHEN** 已认证客户端读取 `agent-hub://health`
- **THEN** 返回服务状态与工具数量

### Requirement: Prompts 列表与获取

MCP 服务 SHALL 提供 `prompts/list` 与 `prompts/get`，至少包含 `summarize-orders` 与 `improve-resume`；prompts MUST 声明参数并可返回带角色与内容的提示消息。

#### Scenario: 列出 prompts
- **WHEN** 客户端请求 `prompts/list`
- **THEN** 返回两个 prompt 的名称、描述与参数

#### Scenario: 获取 prompt
- **WHEN** 客户端用合法参数请求 `prompts/get`
- **THEN** 返回可直接交给模型的消息列表；缺少必填参数时返回协议错误

### Requirement: 进度通知

当 `tools/call` 携带 `_meta.progressToken` 时，服务端 SHALL 至少发送开始与结束进度通知；长任务 MAY 发送中间进度。未携带 token 时 MUST NOT 发送无关进度通知。

#### Scenario: 带 token 的工具调用
- **WHEN** 客户端带 `progressToken` 调用工具
- **THEN** 客户端收到至少两条进度通知，且最终工具结果仍正常返回

#### Scenario: 不带 token
- **WHEN** 客户端调用工具但未提供 `progressToken`
- **THEN** 服务端不发送进度通知，不报错

### Requirement: Bearer 鉴权与错误

所有 MCP 传输的请求 MUST 校验 `Authorization: Bearer <access_token>`；缺失或无效令牌 MUST 返回 401，且不得执行任何工具、资源或 prompt 逻辑。

#### Scenario: 缺少令牌
- **WHEN** 客户端未携带 Bearer 令牌连接任意 MCP 传输
- **THEN** 返回 401 与 `WWW-Authenticate`，不创建会话、不执行工具

#### Scenario: 令牌无效
- **WHEN** 客户端携带过期或签名错误的令牌
- **THEN** 返回 401，响应中不包含 token 内容或用户敏感信息

#### Scenario: 已认证请求
- **WHEN** 客户端携带有效令牌
- **THEN** 工具、resources 与 prompts 在对应用户权限内正常工作
