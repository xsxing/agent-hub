# Tasks

## 1. MCP 池超时与错误映射

- [x] 1.1 在 `tool-bridge/tool_bridge/pool.py` 增加 `MCP_POOL_ACQUIRE_TIMEOUT` 配置、`McpPoolBusy` 异常与等待 deadline；验证：`tests/test_mcp_pool.py::test_acquire_timeout_returns_busy` 通过。
- [x] 1.2 在 `client.py` 将 `McpPoolBusy` 映射为 `McpCallError("busy")`，在 `app.py` 映射为 503 `mcp_pool_busy`；验证：`tests/test_mcp_pool.py::test_busy_error_maps_to_503` 通过。

## 2. 池可观测性

- [x] 2.1 `McpClient.snapshot()` 暴露池快照，Tool Bridge `/health` 返回 `{status, pool}`；验证：`tests/test_integration.py` 的 health 断言与 `tests/test_tool_bridge_credentials.py` 通过。

## 3. Tool Bridge worker 可配置

- [x] 3.1 在 `deploy/docker-compose.yml` 用 `TOOL_BRIDGE_WORKERS` 注入 `--workers`，更新 `.env.example` 与 `docs/operations.md`；验证：`TOOL_BRIDGE_WORKERS=3 docker compose config` 渲染 3，实际容器 `docker top` 显示 3 个 worker，恢复默认后为 2。

## 4. Embedding / rerank 客户端复用

- [x] 4.1 在 `knowledge/embeddings.py`、`knowledge/rerank.py` 增加按事件循环的 provider 缓存、`reset_provider_cache()` 与 `close_provider_cache()`；`app.py` shutdown 时关闭；验证：`tests/test_knowledge_provider_cache.py` 通过。
- [x] 4.2 保留同步调用（无事件循环）不缓存的兼容行为；验证：`tests/test_knowledge_rerank.py` 通过。

## 5. 文档与规范

- [x] 5.1 更新 `docs/operations.md`、`docs/agent-framework.md`、`.env.example` 的新配置与池行为说明；验证：`grep -n "TOOL_BRIDGE_WORKERS\|MCP_POOL_ACQUIRE_TIMEOUT"` 在文档中存在。
- [x] 5.2 直接修正 `openspec/specs/mcp-connection-reuse/spec.md` 的 Purpose（异步 API、池繁忙超时与可观测性）；验证：`openspec validate mcp-connection-reuse --type spec --strict` 通过。
- [x] 5.3 更新测试预期（health 快照、busy 503），并新增 provider 缓存测试；验证：全量 `uv run pytest -q` 为 1179 passed，`mypy`、`ruff`、pre-commit 通过。

## 6. 浏览器端到端验证

- [x] 6.1 浏览器走通 general agent 的 `list_orders`，确认 MCP 池 `created=1/hits=5`；验证：页面出现 `工具 · list_orders`，控制台无错误。
- [x] 6.2 浏览器创建知识库、上传 Markdown、绑定并检索，确认 embedding/rerank 被调用；验证：页面引用 `KB-BROWSER-OK-0613`，`ollama /v1/embeddings` 与 `infinity /rerank` 均返回 200。
- [x] 6.3 浏览器开启工作区工具，批准 `terminal` 审批并执行命令；验证：页面输出 `/workspace` 与 `browser-sandbox-ok`，容器 `network=none`、只读根、非 root、cap-drop、仅挂工作区目录。
- [x] 6.4 清理浏览器测试用户、知识库、会话、容器、卷目录与 LangGraph 数据；恢复 `AGENT_WORKSPACE_TOOLS_ENABLED=false`；验证：相关计数为 0，全栈 healthy。

## Workflow follow-up

- 归档本 change，并让 OpenSpec 将 `mcp-connection-reuse` 的 delta 同步到主 spec。
- 归档后复查 `/health` 快照与 `busy` 503 行为。
