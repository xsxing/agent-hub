# Proposal

## Why

Tool Bridge 每次 `list_tools` / `call_tool` 都新建一次 MCP 会话：新的 HTTP 客户端、Streamable HTTP 连接、初始化握手，然后才发一次工具请求。高频调用时握手成本占比很高，README「已知限制」第 2 条一直存在。

## What Changes

- 在 Tool Bridge 进程内增加 MCP 会话池：按 `(MCP URL, token hash)` 复用已初始化的 `ClientSession` 与底层 HTTP 客户端。
- 池有上限与空闲 TTL：超过上限按 LRU 回收，空闲会话自动关闭；每个会话同一时刻只处理一个请求（避免并发复用同一 MCP 会话）。
- 认证/网络/协议错误时关闭并移除该会话，下一次调用重建；不自动重试非幂等工具调用。
- 保持 `McpClient.list_tools` / `call_tool` 的同步调用方式、返回形状与错误分类不变；Tool Bridge 外部 API 与配置不变。
- 新增池配置（最大会话数、空闲秒数、每 token 最大会话数）与日志/计数；token 只以哈希作为 key，不写入日志。
- 进程退出/worker 关闭时关闭所有会话，避免连接泄漏。
- 不改变 Hub Server `/mcp` 协议；不引入跨 worker 共享池。

## Capabilities

### New Capabilities

- `mcp-connection-reuse`: 定义 Tool Bridge 复用 MCP 会话、连接池上限与 TTL、错误回收、并发与 token 隔离、对外行为不变。

### Modified Capabilities

（无。现有 `/mcp` 与 Tool Bridge 行为没有正式 spec；不修改 `openspec/specs/` 下已有规范。）

## Impact

- 代码：`tool-bridge/tool_bridge/client.py`、新增池模块/配置、app 创建与退出钩子。
- 配置：可选 `MCP_POOL_MAX_SESSIONS`、`MCP_POOL_IDLE_SECONDS`、`MCP_POOL_MAX_PER_TOKEN`。
- 部署：tool-bridge 镜像重建；无数据库、无 gateway 路由、无外部 API 变更。
- 测试：假 MCP 服务统计连接数、复用、TTL/LRU、auth/network 回收、并发、token 隔离、关闭。
- 文档：README / `docs/agent-framework.md` 说明连接复用与配置。
