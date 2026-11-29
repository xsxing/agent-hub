# Tasks

## 1. 池基础

- [x] 1.1 新增 Tool Bridge 池配置读取：`MCP_POOL_MAX_SESSIONS`（默认 100）、`MCP_POOL_IDLE_SECONDS`（默认 300）、`MCP_POOL_MAX_PER_TOKEN`（默认 1）；非法值回退默认并记 warning。验证：单测覆盖缺失、合法、非法、0 值。
- [x] 1.2 实现 `McpConnectionPool`：后台事件循环线程、`run_coroutine_threadsafe` 提交、`close_all()`；同步 `McpClient` 使用该池。验证：`uv run pytest -q tests/test_mcp_client_forward.py` 通过，进程退出不挂起。
- [x] 1.3 条目结构：`AsyncClient` + `ClientSession` + `asyncio.Lock` + `last_used`；建立时执行一次 `initialize`。验证：假 MCP 服务统计初始化次数。

## 2. 会话复用

- [x] 2.1 `list_tools` 与 `call_tool` 走池：同一 `(url, token hash)` 连续调用复用会话。验证：测试服务连接/初始化计数为 1，第二次调用不新建。
- [x] 2.2 保持返回形状与错误分类：`ToolInfo`、`ToolResult`、`McpCallError.kind` 不变。验证：现有工具桥测试与新增断言通过。
- [x] 2.3 不同 token 使用不同会话，不共享鉴权上下文。验证：两个 token 的假服务分别看到自己的 Authorization 头，互不串用。

## 3. 生命周期与错误回收

- [x] 3.1 空闲 TTL 回收：超过 `MCP_POOL_IDLE_SECONDS` 的条目被关闭并移除。验证：可注入时钟的测试；下次调用新建会话。
- [x] 3.2 全局上限 LRU：超过 `MCP_POOL_MAX_SESSIONS` 时回收最久未使用条目。验证：条目数不超过上限，最旧条目被关闭。
- [x] 3.3 错误回收：auth / network / protocol 错误关闭并移除条目；下一次调用重建；`call_tool` 不自动重试。验证：假服务分别返回 401、连接断开、协议错误。
- [x] 3.4 进程/worker 关闭：`atexit` 与显式 `close_all()` 关闭所有会话。验证：关闭后假服务观察不到残留会话，进程正常退出。

## 4. 并发与隔离

- [x] 4.1 同一 token 并发调用在条目 `asyncio.Lock` 上串行；不同 token 并行。验证：并发测试无协议错误、无串帧；耗时/调用顺序符合预期。
- [x] 4.2 池键使用 token 哈希；日志/指标不含完整 token。验证：捕获日志与指标标签，断言不出现 token 原文。
- [x] 4.3 测试隔离：提供 fixture/`close_all()`，避免全局池在用例间串会话；验证：连续运行两次测试结果一致。

## 5. 文档与验证

- [x] 5.1 更新 README / `docs/agent-framework.md`：连接复用、配置项、多 worker 连接上限、回滚开关。验证：文档中的环境变量与默认值可在代码中查到。
- [x] 5.2 回归：`uv run pytest -q tests/test_mcp_client_forward.py tests/test_integration.py tests/test_mcp_endpoint.py tests/test_tool_bridge_credentials.py` 通过。
- [x] 5.3 远端 `192.168.192.14` 部署后冒烟：Tool Bridge 连续两次工具调用成功；日志/指标显示复用；重启后仍正常。验证：远端 compose healthy、gateway 200、无连接泄漏。

## Workflow follow-up

- 完成 review 后归档 `reuse-mcp-connections`。
- 与 `add-mcp-server-capabilities` 分开实施；本变更不依赖 MCP 传输迁移，但应在其后做一次端到端回归。
