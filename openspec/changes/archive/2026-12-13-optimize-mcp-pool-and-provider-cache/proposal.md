# Proposal

## Why

Tool Bridge 的 MCP 会话池在容量已满且全部会话忙时只会在 `wakeup` 上无限等待，没有可配置的获取超时，也没有对外指标；Tool Bridge 的 uvicorn worker 数写死在镜像 CMD 中；embedding / rerank provider 在每次请求时重新构造 `AsyncOpenAI` / `httpx.AsyncClient`，没有跨请求复用连接。这些都会在高并发或知识库高频检索时放大延迟与资源消耗。

## What Changes

- 新增 `MCP_POOL_ACQUIRE_TIMEOUT`（默认 10 秒，`0` = 不超时）：等待可用会话超时时返回新的 `busy` 分类，Tool Bridge HTTP 层映射为 **503 `mcp_pool_busy`**。
- Tool Bridge `/health` 返回当前 worker 的池快照：`entries`、`max_sessions`、`max_per_token`、`acquire_timeout`、`created`、`hits`、`misses`、`evictions`、`errors`；不包含 token。
- 新增 `TOOL_BRIDGE_WORKERS`（默认 2），通过 compose `command` 注入 uvicorn `--workers`；镜像 CMD 保留默认值作为兜底。
- embedding / rerank provider 增加按事件循环的客户端缓存：相同配置复用，配置/凭据变化重建，应用 shutdown 时关闭。
- 修正 `mcp-connection-reuse` 的 Purpose 与“对外行为与错误分类”描述（原“同步 API”与新增 `busy` 分类）。
- 更新 `.env.example`、`docs/operations.md`、`docs/agent-framework.md` 与相关测试。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `mcp-connection-reuse`: 新增池满等待超时与 `/health` 池快照要求；修改错误分类要求，允许新增 `busy` 分类并映射为 503，同时把“同步签名”修正为 `alist_tools` / `acall_tool` 异步签名。

## Impact

- 代码：`tool-bridge/tool_bridge/pool.py`、`client.py`、`app.py`；`agent-runtime/agent_runtime/knowledge/embeddings.py`、`rerank.py`、`app.py`。
- 部署：`deploy/docker-compose.yml`、`deploy/.env.example`；新增 `TOOL_BRIDGE_WORKERS`、`MCP_POOL_ACQUIRE_TIMEOUT`。
- 文档：`docs/operations.md`、`docs/agent-framework.md`。
- 测试：`tests/test_mcp_pool.py`、`tests/test_integration.py`、`tests/test_tool_bridge_credentials.py`、新增 `tests/test_knowledge_provider_cache.py`。
- 兼容性：默认值保持现有行为；`busy` 是新增错误分类，原有 auth/network/protocol 映射不变；无数据库迁移。
