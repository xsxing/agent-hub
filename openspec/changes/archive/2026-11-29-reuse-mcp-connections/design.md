# Design

## Context

- `tool-bridge/tool_bridge/client.py` 的 `McpClient._session` 每次调用都创建 `httpx2.AsyncClient`、`streamable_http_client` 与 `ClientSession`，并执行一次 `initialize`。
- 同步接口 `list_tools` / `call_tool` 通过 `asyncio.run` 执行协程；这是在 Flask 同步视图里使用的。
- Tool Bridge 由 gunicorn 运行（默认 2 个 sync worker），每个 worker 是独立进程；没有跨进程共享状态。
- MCP 会话带用户 Bearer token；不同用户不能共享鉴权上下文。

## Goals / Non-Goals

**Goals:**

- 同一 worker、同一 URL、同一 token 的连续调用复用会话与初始化握手。
- 池有界、可空闲回收、错误可重建，且不改变同步 API 与错误分类。
- 并发安全、token 隔离、日志不泄漏 token。
- 进程/worker 退出时关闭会话。

**Non-Goals:**

- 不做跨 worker/跨进程共享池；不做分布式会话。
- 不改变 Hub Server `/mcp` 协议或工具语义。
- 不自动重试非幂等工具调用。
- 不实现连接预热、健康检查或后台主动重连。

## Decisions

### 1. 每个 worker 一个事件循环线程 + 会话池

新增 `McpConnectionPool`：

- 进程内单例；启动一个后台线程运行 `asyncio` 事件循环。
- 同步 `list_tools` / `call_tool` 通过 `asyncio.run_coroutine_threadsafe(...).result(timeout)` 提交到该循环，不再每次 `asyncio.run`。
- 池只在该事件循环内读写，避免跨线程锁；同步层只做提交与超时。

- 理由：MCP SDK 是异步的，而 Tool Bridge 视图是同步的；一个常驻循环可同时承载多个会话。
- 替代方案：每个调用线程一个事件循环。放弃，因为会话不能跨循环复用。
- 替代方案：把所有视图改 async/ASGI。放弃，超出本次范围。

### 2. 池键与条目

- 键：`(mcp_url, sha256(token).hexdigest())`；无 token 时用固定 anonymous 键（仅用于允许匿名的调用）。
- 条目：`AsyncClient`、`ClientSession`、`asyncio.Lock`、`last_used`、`created_at`。
- 初始化：建立条目时执行一次 `initialize`；后续调用直接复用。
- token 仅存在于条目的 HTTP headers 和原始请求上下文，不作为池键、日志或指标标签。

- 理由：同一用户/服务复用；不同 token 严格隔离。
- 替代方案：按 URL 池化、每次请求换 header。放弃，MCP 会话绑定鉴权上下文，混用会串用户。

### 3. 有界 LRU + 空闲 TTL

- 配置：`MCP_POOL_MAX_SESSIONS`（默认 100）、`MCP_POOL_IDLE_SECONDS`（默认 300）、`MCP_POOL_MAX_PER_TOKEN`（默认 1）。
- 获取条目时先清理 `last_used + idle < now` 的条目；超过全局上限时关闭最久未使用条目。
- 每个 token 默认一个条目；同一 token 的并发调用在该条目的 `asyncio.Lock` 上串行。
- 若未来需要更高并发，可把 per-token 上限提高到 N，并为每个 token 维护条目列表；本次默认 1。

- 理由：MCP `ClientSession` 不保证同一会话并发安全；串行最简单、正确。
- 替代方案：同一 token 多会话并发。放弃，复杂且需要验证服务端会话模型。

### 4. 错误回收，不自动重试

- auth 错误（`McpCallError.kind="auth"`）、network、protocol 错误：关闭并从池中移除条目。
- `call_tool` 不自动重试（工具可能非幂等）；`list_tools` 也保持不重试，下一次调用自然重建。
- 连接建立/初始化失败：不放入池，按原错误返回。
- 超时：关闭条目并返回原 network/timeout 错误。

- 理由：保持现有错误语义与副作用安全；重试策略应由调用方决定。
- 替代方案：失效后自动重试一次。放弃，可能重复执行写工具。

### 5. 关闭与生命周期

- 注册 `atexit` 与 gunicorn worker 退出处理：向事件循环提交关闭所有条目，停止循环。
- 关闭条目时依次关闭 `ClientSession`/`AsyncClient`；关闭失败只记日志，不阻塞退出。
- 懒清理：每次获取/释放时顺带清理过期条目，不额外起定时任务。
- 池指标：entries、hits、misses、evictions、errors；只记数值与 URL 主机，不记 token。

### 6. 配置与兼容

- 环境变量在首次创建池时读取；非法值回退默认并记 warning。
- `McpClient` 的公开方法与返回类型不变；`McpCallError.kind` 保持 auth/network/protocol。
- 现有测试中每个用例新建 `McpClient` 时，可通过显式 `close()`/fixture 清理池，避免测试间串会话。
- 多个 gunicorn worker 各自有池；总连接数约为 `workers × max_sessions`，文档注明。

## Risks / Trade-offs

- [MCP 会话并发不安全] → 每 token 一个条目 + asyncio.Lock 串行；per-token 上限默认 1。
- [token 过期后复用旧会话] → auth 错误立即回收；下一次重建。
- [池泄漏/连接不关闭] → 懒清理 + atexit/worker 退出关闭；测试覆盖。
- [gunicorn worker 退出时事件循环阻塞] → 关闭提交加超时，失败只记日志。
- [多 worker 连接数叠加] → 文档给出 `workers × max_sessions` 上限；默认值保守。
- [测试间共享全局池] → 提供 `close_all()`/fixture；测试断言隔离。
- [不自动重试导致偶发失败] → 保持原有错误语义；由调用方决定重试。

## Migration Plan

- 无数据库/API 变更；重建 tool-bridge 镜像并重启。
- 可通过环境变量关闭复用（`MCP_POOL_MAX_SESSIONS=0` 时每次新建）作为回滚/排障开关。
- 回滚到旧提交即可恢复每调用新建。

## Open Questions

（无。）
