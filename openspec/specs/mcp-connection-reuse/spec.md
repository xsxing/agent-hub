# mcp-connection-reuse Specification

## Purpose

让 Tool Bridge 在同一个 MCP 服务与同一用户令牌下复用已初始化的 MCP 会话，降低握手开销，同时保持现有同步 API、错误分类和用户隔离不变。

## Requirements

### Requirement: 复用同一 MCP 会话

对于相同的 MCP URL 与同一 access token，连续的 `list_tools` / `call_tool` MUST 复用同一个已初始化会话；不得每次调用重新建立 HTTP 客户端、传输连接和初始化握手。

#### Scenario: 连续工具调用
- **WHEN** 同一进程用同一 token 连续调用两次 `call_tool`
- **THEN** 假 MCP 服务只观察到一次初始化与一个会话，两次调用复用该会话

#### Scenario: 不同 token
- **WHEN** 两个用户分别调用工具
- **THEN** 两个请求使用不同会话，不共享鉴权上下文

### Requirement: 连接池有上限与空闲回收

连接池 MUST 限制最大会话数并支持空闲 TTL；超过上限时按最近最少使用回收，空闲超过 TTL 的会话 MUST 被关闭并移除。

#### Scenario: 超过上限
- **WHEN** 活跃会话数达到配置上限后出现新 token
- **THEN** 回收最久未使用的会话，再为新 token 建立会话

#### Scenario: 空闲超时
- **WHEN** 会话空闲时间超过 `MCP_POOL_IDLE_SECONDS`
- **THEN** 会话被关闭，后续调用重新建立会话

### Requirement: 错误后回收并重建

认证失败、网络错误或协议错误发生时，相关会话 MUST 被关闭并从池中移除；下一次调用 MUST 重新建立会话，不得继续复用已知损坏的连接。

#### Scenario: 令牌失效
- **WHEN** 复用会话收到 401/未认证错误
- **THEN** 该会话被移除，调用返回原有 auth 错误；下一次调用新建会话

#### Scenario: 网络错误
- **WHEN** 连接断开或传输失败
- **THEN** 会话被移除，调用返回原有 network 错误；下一次调用重建

### Requirement: 并发安全

同一会话同一时刻 MUST 只处理一个请求；并发调用同一 token 时 MUST 串行等待或使用独立会话，不得并发写入同一 MCP 会话。

#### Scenario: 同一 token 并发
- **WHEN** 两个请求同时使用同一 token
- **THEN** 请求按顺序执行，不出现帧交错或协议错误

#### Scenario: 不同 token 并发
- **WHEN** 不同 token 同时调用
- **THEN** 各自会话可并行处理，互不阻塞

### Requirement: 对外行为与错误分类不变

Tool Bridge 的 `list_tools` / `call_tool` 同步签名、返回结构与 `McpCallError.kind`（auth/network/protocol）MUST 保持不变；连接复用不得改变工具结果文本。

#### Scenario: 工具结果
- **WHEN** 同一工具通过复用会话调用
- **THEN** 返回的文本、`is_error` 与 `data` 与改动前一致

#### Scenario: 错误映射
- **WHEN** 上游返回未认证、网络失败或协议错误
- **THEN** 调用方仍收到原来的 `auth` / `network` / `protocol` 分类

### Requirement: 会话关闭与凭据隐私

进程退出或 worker 关闭时 MUST 关闭池内所有会话；token MUST 只以不可逆哈希作为池键，MUST NOT 出现在日志、指标标签或错误信息中。

#### Scenario: 进程关闭
- **WHEN** Tool Bridge 进程正常退出
- **THEN** 所有池内会话被关闭，不留下未释放连接

#### Scenario: 日志与指标
- **WHEN** 记录池大小、命中/未命中或回收日志
- **THEN** 日志中不出现完整 access token
