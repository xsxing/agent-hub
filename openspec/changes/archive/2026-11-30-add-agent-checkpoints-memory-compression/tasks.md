# Tasks

## 1. LangGraph 运行时替换

- [x] 1.1 完成依赖 spike：加入 `langgraph`、`langgraph-checkpoint-postgres`、`langchain-core`、`langmem`、`psycopg[binary]`，验证 `AsyncPostgresSaver`、`AsyncPostgresStore`、`interrupt()`/`Command(resume=...)` 与现有 asyncpg 业务库、FastAPI 生命周期共存；记录锁定版本
- [x] 1.2 定义 LangGraph 共享状态 schema 与 chat/resume/general 图（`prepare_context`、`model`、`execute_tools`、`finish` 节点）；删除自研 `framework/agent.py` 循环；验证单 agent 对话、工具循环与停止原因测试通过
- [x] 1.3 实现 `BaseChatModel` 适配器包装现有 LLMGateway，保留 auth/network/api 错误分类；验证模型错误映射测试通过
- [x] 1.4 实现 `execute_tools` 节点包装 `ResolvedTools.execute`，保留 allow/deny、破坏性过滤、MCP/Tool Bridge 与工作区语义；验证工具回归测试通过
- [x] 1.5 将节点/模型/工具事件映射到 `agent_events`，消息在完成时写入 `messages`；验证事件顺序与回放测试通过
- [x] 1.6 将 planning/executor/delegate/handoff 迁移为 LangGraph 子图或专用节点，保留深度/调用预算/事件归属；验证编排回归测试通过
- [x] 1.7 聊天与简历端点改为统一 run 响应 `{run_id, session_id, status, reply?, approval?}`；同步更新错误映射；验证 API 测试通过
- [x] 1.8 `sessions` 增加 `langgraph_thread_id`，部署迁移服务调用 `AsyncPostgresSaver.setup()`/`AsyncPostgresStore.setup()`；验证跨进程恢复同一 thread 的集成测试通过

## 2. Checkpoint 与回退

- [x] 2.1 新增 `agent_checkpoints` 模型与 Alembic 迁移，字段包含 `langgraph_thread_id`、`langgraph_checkpoint_id`、消息/事件游标与 `state` JSONB；验证迁移与 `alembic check`
- [x] 2.2 实现成功 run 后自动 checkpoint 与手动 checkpoint 接口，记录 LangGraph checkpoint id 与领域快照；验证自动/手动创建与列表测试
- [x] 2.3 实现回退：运行中 409、二次确认、恢复简历、截断消息/事件/runs/approvals/checkpoints、fork 新 thread、更新 `sessions.langgraph_thread_id`、追加回退提示；验证回退与幂等测试
- [x] 2.4 实现简历快照与恢复：只记录本会话触碰的简历，通过 Tool Bridge 按标题恢复/删除；验证恢复、撤销新简历、其他会话不受影响
- [x] 2.5 编写 checkpoint/回退端到端测试（越权 404、运行中 409、回退后摘要与 memory 一致）；验证测试全绿
- [x] 2.6 更新 API 文档与 README 的 checkpoint/回退说明

## 3. 用户审批

- [x] 3.1 在 `AgentSpec` 增加 `ApprovalPolicy`（`destructive`/`all`/`none` + 显式工具集合），默认拦截写工具与 `destructive` 工具；验证策略解析测试
- [x] 3.2 新增 `agent_approvals` 模型/迁移与生命周期（pending/approved/rejected/expired/cancelled），写入审批事件；验证状态机与幂等测试
- [x] 3.3 `execute_tools` 节点在需要审批时调用 `interrupt()`，聊天端点返回 `requires_approval`；决策端点用 `Command(resume=...)` 恢复并返回统一 run 结果；验证批准、拒绝、多次中断测试
- [x] 3.4 实现超时清理任务（条件 UPDATE 抢占）与取消联动：超时按拒绝恢复图，取消把 pending 置 `cancelled` 并终止运行；验证超时、取消、重复决策测试
- [x] 3.5 更新审批 API/预设配置文档，验证写工具默认需要审批

## 4. Memory 管理

- [x] 4.1 配置 LangGraph Store（用户命名空间 + pgvector 检索）与 `agent_memory_settings` 表；实现 memory 列表、新增、编辑、停用、删除接口；验证存储与管理 API 测试
- [x] 4.2 实现 memory 提炼：每次成功 run 后异步执行，LangMem 或等价提炼器输出 0-3 条，规范化去重并写入 Store；验证提炼成功、无内容、失败静默
- [x] 4.3 在 `prepare_context` 注入 memory：按相关度/更新时间与 token 预算格式化到 system prompt，关闭开关时不注入；验证注入、截断、用户隔离测试
- [x] 4.4 新增 Memory 管理页面、路由与导航，支持总开关；验证 `npm run build` 与页面交互
- [x] 4.5 更新 memory 隐私/管理文档，验证删除后不再注入

## 5. 上下文压缩

- [x] 5.1 模型配置新增 `context_window`：Hub Server 模型/迁移/API、Settings 页面输入与供应商预设兜底；验证保存、读取、回退与压缩预算使用测试
- [x] 5.2 在 `prepare_context` 实现 token 估算（litellm 优先）、模型感知预算、输出/工具预留与 80% 触发；验证阈值内/超阈值测试
- [x] 5.3 实现工具结果清理：旧 ToolMessage 替换为引用，保留最近 K 条与单条上限；验证清理与超大输出截断测试
- [x] 5.4 实现结构化累计摘要与 `session_summaries` 持久化，合并旧摘要与移出窗口内容；验证结构化字段、累计摘要与凭据不泄漏测试
- [x] 5.5 用响应 `usage.prompt_tokens` 校准估算并实现滞回，避免频繁压缩；验证校准与不抖动测试
- [x] 5.6 新增 `GET .../context`、`POST .../compact` 与前端占用条/摘要卡片/手动压缩；验证接口、页面与继续对话
- [x] 5.7 编写压缩与 checkpoint 联动测试：回退恢复旧摘要并删除之后版本；验证测试全绿

## 6. 前端统一改造

- [x] 6.1 更新 `api/agent.js`：统一 run 响应、approval resume、checkpoint、context；新增 `api/memory.js`；验证构建通过
- [x] 6.2 重写 `useConversation` 状态机：completed 写回复、requires_approval 展示审批、决策后继续、checkpoint 列表/恢复、上下文状态；验证聊天页与简历页行为
- [x] 6.3 `AgentChat` 增加审批卡片、checkpoint 时间线与回退二次确认、上下文占用/摘要/手动压缩；验证三个对话页复用
- [x] 6.4 新增 `MemoryView` 与导航，`SettingsView` 增加 `context_window`；验证普通用户可见、管理员配置保存
- [x] 6.5 运行 `npm run build`，并用浏览器 MCP 在 3000 端口验收审批、回退、Memory、压缩

## 7. 集成与收尾

- [x] 7.1 运行 `uv run pytest -q`、`uv run ruff check .`、`uv run mypy`，三者全部通过
- [x] 7.2 通过 gateway 冒烟：普通聊天、写工具审批→批准/拒绝、自动 checkpoint→回退、memory 提炼/注入、长对话压缩；记录响应与数据状态
- [x] 7.3 删除不再使用的自研循环/旧兼容代码，`grep` 确认无 legacy 路径与旧响应分支；验证全量测试仍通过
- [x] 7.4 更新 README、`docs/agent-framework.md`、API 列表、环境变量与迁移说明；验证 Alembic downgrade 与文档命令可执行

## Workflow follow-up

- 实现完成并通过评审后，按 OpenSpec 流程归档本 change。
- 归档后复核 `agent-runtime` 事件、互斥/取消与统一 run 响应的增量是否正确合并。
