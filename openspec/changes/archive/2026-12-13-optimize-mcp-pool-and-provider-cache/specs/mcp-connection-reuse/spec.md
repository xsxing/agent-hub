# Spec Delta

## MODIFIED Requirements

### Requirement: 对外行为与错误分类不变

Tool Bridge 的 `alist_tools` / `acall_tool` 异步签名、返回结构与 `McpCallError.kind` MUST 保持向后兼容；原有 `auth` / `network` / `protocol` 分类不得改变。池内等待可用会话超时 MUST 新增 `busy` 分类，并映射为 503 `mcp_pool_busy`；连接复用不得改变工具结果文本。

#### Scenario: 工具结果
- **WHEN** 同一工具通过复用会话调用
- **THEN** 返回的文本、`is_error` 与 `data` 与改动前一致

#### Scenario: 错误映射
- **WHEN** 上游返回未认证、网络失败或协议错误
- **THEN** 调用方仍收到原来的 `auth` / `network` / `protocol` 分类

#### Scenario: 池繁忙
- **WHEN** 池内没有可用会话且等待超过 `MCP_POOL_ACQUIRE_TIMEOUT`
- **THEN** 调用方收到 `busy` 分类，Tool Bridge 返回 503 `mcp_pool_busy`

## ADDED Requirements

### Requirement: 池满等待超时

当池内没有可用会话且达到容量上限时，调用方 MUST 最多等待 `MCP_POOL_ACQUIRE_TIMEOUT`（默认 10 秒）；超时 MUST 返回 `busy` 分类，由 Tool Bridge 映射为 503 `mcp_pool_busy`，且 MUST NOT 自动重试。配置为 `0` 时 MUST 不设等待上限。

#### Scenario: 等待超时
- **WHEN** 池内会话全部忙且调用方等待超过配置值
- **THEN** 调用方收到 `busy` 分类，HTTP 返回 503 `mcp_pool_busy`

#### Scenario: 关闭超时
- **WHEN** `MCP_POOL_ACQUIRE_TIMEOUT=0` 且池内暂时无可用会话
- **THEN** 调用方继续等待，直到有会话释放或被取消

### Requirement: 池可观测性

Tool Bridge `/health` MUST 返回当前 worker 的池计数快照，至少包含 `entries`、`max_sessions`、`max_per_token`、`acquire_timeout`、`created`、`hits`、`misses`、`evictions`、`errors`；快照 MUST NOT 包含 access token 或 token 哈希。

#### Scenario: 健康检查返回池快照
- **WHEN** 调用 Tool Bridge `/health`
- **THEN** 响应包含 `pool` 对象及上述计数字段，且不含 token

#### Scenario: 每个 worker 独立
- **WHEN** Tool Bridge 以多个 uvicorn worker 运行
- **THEN** 快照只反映处理该请求的 worker 的池
