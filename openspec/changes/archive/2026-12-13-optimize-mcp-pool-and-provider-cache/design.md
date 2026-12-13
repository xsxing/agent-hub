# Design

## Context

实现已落地并通过测试，本设计记录关键取舍：

- MCP 池按 `(MCP URL, sha256(token))` 复用会话，默认每 token 1 条、全局 100 条；池满且全部忙时当前会无限等待。
- Tool Bridge 镜像 CMD 写死 `--workers 2`，Compose 未提供覆盖。
- embedding / rerank provider 每次 `get_provider()` / `get_reranker()` 都新建客户端；provider 由全局环境配置决定，配置变化很少。

## Goals / Non-Goals

**Goals:**

- 给池内等待一个可配置上限，并把“池繁忙”与网络/协议错误区分开（503 vs 502）。
- 让 `/health` 暴露每 worker 的池计数，便于排障和容量观察。
- 让 Tool Bridge 进程 worker 数可由部署配置覆盖，同时保留镜像默认值。
- 复用 embedding / rerank 的 HTTP 客户端，避免每次请求重建连接。

**Non-Goals:**

- 不改变会话复用键、池容量、空闲 TTL、LRU 或错误回收语义。
- 不引入通用资源池抽象，也不改变 knowledge 检索/重排的评分逻辑。
- 不新增指标系统（Prometheus 等）；`/health` 只是 JSON 快照。

## Decisions

- **acquire 超时默认 10 秒，`0` 表示不超时。** 与 `McpClient.timeout` 的量级一致；超时抛 `McpPoolBusy`，`McpClient` 映射为 `McpCallError("busy")`，Tool Bridge 映射为 503 `mcp_pool_busy`。这样调用方能区分“上游不可用”（502）和“自身池饱和”（503），且不自动重试。
- **超时按 acquire 整体计时。** 在 `_acquire` 入口记录 deadline，每次等待 `wakeup` 时用剩余时间 `asyncio.wait_for`；会话创建本身仍受传入的 MCP 调用 timeout 约束。
- **`/health` 返回当前 worker 的池快照。** Tool Bridge 有 N 个 uvicorn worker，每个 pool 独立；健康检查请求只会命中其中一个 worker，文档明确说明这是“当前 worker”的快照，不聚合。
- **provider 缓存按事件循环隔离，键包含全部构造参数。** embedding 键含 `base_url`、`sha256(api_key)`、model、dim、batch_size、timeout；rerank 键含 provider 类型、base_url、model、timeout。同步调用（测试）没有运行中的 loop 时不缓存，保持原行为。
- **provider 缓存不设 TTL。** 这是长期 HTTP 客户端而非业务数据；配置是全局/环境级的，键数量很少，TTL 只会带来无意义的重建。配置/凭据变化产生新键；应用 shutdown 调用 `close_provider_cache()`；测试用 `reset_provider_cache()`。若未来配置变为按用户/会话变化，再引入 LRU + 淘汰关闭。
- **worker 数通过 Compose `command` + `TOOL_BRIDGE_WORKERS` 注入。** 镜像 CMD 保留 `--workers 2` 作为不经 Compose 时的默认；Compose 把变量传入容器并由 `sh -c` 展开。

## Risks / Trade-offs

- [503 是新增错误分类] → 仅用于池饱和；原有 auth/network/protocol 语义不变；文档与测试覆盖。
- [超时可能让排队请求提前失败] → 默认 10 秒与操作超时同量级；可调大或设 0 恢复无限等待。
- [provider 缓存无上限] → 当前配置全局、键极少；若未来按用户配置，需加 LRU 并关闭淘汰客户端。
- [`/health` 只反映单个 worker] → 文档明确 per-worker；需要全量指标时应采集每个 worker 或引入指标系统。
- [缓存客户端生命周期] → 应用 shutdown 统一关闭；事件循环销毁时 WeakKeyDictionary 自动释放。

## Migration Plan

无数据库迁移。部署时按需设置 `TOOL_BRIDGE_WORKERS` / `MCP_POOL_ACQUIRE_TIMEOUT`；重建 Tool Bridge 与 Agent Runtime 镜像即可。回滚可直接恢复旧镜像；新增环境变量未设置时使用默认值。
