# Tasks

## 1. 依赖与脚手架

- [x] 1.1 在 `agent-runtime/pyproject.toml` 加入 `pydantic>=2`、`litellm`、`fastmcp`，运行 `uv lock` 与 `uv sync`，验证与现有 `openai==3.60.0`、`httpx2` 无解析冲突
- [x] 1.2 运行 `scripts/requirements.sh` 重新导出三个 `requirements.txt`，验证 `uv run pytest` 仍能收集全部用例（不要求全绿，先确认环境可用）
- [x] 1.3 创建 `agent-runtime/agent_runtime/framework/` 包骨架（`__init__.py`、`models.py`、`agent.py`、`tools.py`、`llm.py`、`persistence.py`、`workspace.py`、`orchestration.py`、`presets/`），验证 `uv run python -c "import agent_runtime.framework"` 成功
- [x] 1.4 新增集中配置模块（`AGENT_WORKSPACE_ROOT`、`AGENT_WORKSPACE_TOOLS_ENABLED`、`AGENT_MCP_DIRECT`、`AGENT_RETENTION_DAYS` 等），验证单元测试覆盖默认值与非法值
- [x] 1.5 用新依赖构建 agent 镜像，复核健康检查 `start_period` 与 gunicorn `--timeout`，验证 `docker compose build agent` 成功

## 2. P0 模型层与运行时

- [x] 2.1 实现 pydantic `Action`、`Observation`、`Event` 判别联合、`ToolSpec`、`AgentSpec`、`AgentResult`，验证序列化/反序列化、`extra="forbid"` 与事件字段齐全的单测
- [x] 2.2 定义 `LLMGateway` 协议与脚本化 `FakeGateway`，验证 fake 能按序返回文本与工具调用、记录入参
- [x] 2.3 实现 `LitellmGateway` 的供应商映射（deepseek/glm/custom）、工具调用解析与错误归类，验证 mock litellm 的单测覆盖三种 provider 与非法参数
- [x] 2.4 实现 `OpenAICompatibleGateway` 兜底实现，验证与 `LLMGateway` 协议一致、旧 `DeepseekClient` 行为回归通过
- [x] 2.5 实现 `ToolContext`、`ToolBinding`（allow/deny、去重、稳定排序）与 `StaticToolSource`，验证过滤优先级与简历工具定义单测
- [x] 2.6 实现 `RestMcpProxySource`：`GET /api/tools` 发现、60 秒缓存、`POST /api/tools/<name>/call` 执行与 401/502 分类，验证假Tool Bridge与真Tool Bridge测试
- [x] 2.7 实现可选 `FastMcpSource`（`AGENT_MCP_DIRECT=1` 时直连Hub Server `/mcp`），验证默认关闭时不产生直连、开启时能列出工具（无网络时跳过并记录）
- [x] 2.8 实现通用 `run()` 循环与事件发射：无工具、单轮/多轮工具、未知工具、非法参数、循环上限，验证对应单测全部通过
- [x] 2.9 保留 `chat_agent.build_messages` / `resume_agent.run` 兼容层并把 `create_app(deepseek=...)` 适配成 fake 网关，验证现有 `tests/test_agent_chat.py`、`test_agent_resume.py` 不改断言即通过
- [x] 2.10 定义 chat/resume/general 三个 preset 与 `AGENTS` 注册表，验证注册表单测、general 默认 deny `delete_resume`
- [x] 2.11 实现 `GET /api/agents` 与 `/api/agents/<name>/chat`、消息历史、会话模型配置端点，旧端点内部转调，验证新端点测试与旧端点契约测试
- [x] 2.12 用 `AgentResult.executed_tools` 驱动 `suggested_actions`，验证 `resume-suggested-actions` 现有场景全部通过
- [x] 2.13 增加 P0 端到端测试（Hub Server + Tool Bridge真跑、假网关）：注册登录 → general agent 工具调用 → 旧 chat/resume 端点，验证通过并在 README 更新 agent 列表与端点说明

## 3. P1 持久化与事件

- [x] 3.1 新增 Alembic 迁移：`agent_runs`、`agent_events`、`agent_files` 与索引，验证 `upgrade head` / `downgrade` 在独立测试库成功
- [x] 3.2 实现 `RunStore` 生命周期与 `session_id WHERE status='running'` 部分唯一索引，验证并发创建只有一个成功、结束可重新创建
- [x] 3.3 实现 `EventStore` 追加与按 `after_id` + `limit` 分页读取，验证顺序、分页不丢事件、payload 不含令牌/Key 的测试
- [x] 3.4 实现 `FileStore` 协议、`DbFileStore` 与 `LocalFileStore`，验证跨会话隔离、读写一致、缺失文件行为
- [x] 3.5 把事件 sink 接入运行时与应用层，验证成功/失败/loop_cap 的事件落库与 `messages` 视图写入规则
- [x] 3.6 实现取消端点、`cancel_requested` 轮询与幂等语义，验证跨 worker 取消、已完成取消、取消后部分回复
- [x] 3.7 实现事件回放端点（仅本人），验证分页、404 非本人、只读不修改消息
- [x] 3.8 实现用量聚合端点（token/成本/耗时），验证正常与缺失 usage 两种响应
- [x] 3.9 实现保留天数配置与 `scripts/cleanup_agent_data.py`，验证过期数据删除、未过期数据保留
- [x] 3.10 更新数据库/事件文档与 README（表结构、多 worker 语义、保留策略），验证文档中的命令可执行

## 4. P2 Workspace 与内置工具

- [x] 4.1 实现 Workspace 管理：`<root>/<user_id>/<session_id>`、按需创建、0700 权限，验证会话隔离与权限测试
- [x] 4.2 实现路径安全解析：拒绝绝对路径、`..`、符号链接逃逸，验证 `../../etc/passwd`、绝对路径、符号链接测试全部被拒
- [x] 4.3 实现单文件/单会话大小与文件数配额，验证超限写入失败且原文件不变
- [x] 4.4 实现 FileEditor 的 view/create/str_replace/insert，验证正常路径、UTF-8、片段不存在、超限与路径逃逸
- [x] 4.5 实现 Glob/Grep（仅工作区、忽略 `.git` 等、结果上限），验证结果截断与不越界
- [x] 4.6 实现 Terminal 工具：bash 执行、cwd 限定、环境白名单、超时、输出截断、资源限制，验证命令成功、超时终止、输出截断、敏感环境变量不可见
- [x] 4.7 实现工作区工具开关与 preset 门控（默认关闭；chat/resume 永不启用；general/planner/executor 可启用），验证默认与开启两种配置
- [x] 4.8 把终端执行与文件写入写入事件审计，验证事件含命令/路径/退出码/截断标记且不含环境变量值
- [x] 4.9 在 `deploy/docker-compose.yml` 增加 workspace 命名卷与相关环境变量，验证容器内可写、重启后数据保留
- [x] 4.10 增加工作区安全测试组（逃逸、配额、默认关闭、敏感信息泄漏）并更新 README 的安全边界说明，验证 `pytest -k workspace` 全绿

## 5. P3 多 agent 编排

- [x] 5.1 扩展事件与运行模型：`agent`、`parent_run_id`、handoff 字段，验证序列化与回放排序
- [x] 5.2 实现 `delegate` 工具：同会话/同工作区子运行、结果回填、父运行标识，验证子运行读写父文件、事件归属
- [x] 5.3 实现 `handoff` 工具与控制转移，验证正常交接、超过上限终止、消息不丢失
- [x] 5.4 定义 planner/executor preset 与只读工具策略，验证 planner 看不到写/删除工具、executor 可执行
- [x] 5.5 实现编排预算：最大深度 2、总模型调用 32、handoff 3 次，验证超限返回明确状态且不继续递归
- [x] 5.6 实现 planning agent 的端点接入与最终响应（`reply` 为执行结果、事件含两阶段），验证端到端用例
- [x] 5.7 验证子 agent 失败作为观察返回父 agent、整次运行不可恢复时记录 `error` 且保留事件
- [x] 5.8 更新编排文档与 README（preset、限制、事件字段），验证文档示例与测试一致

## 6. 前端

- [x] 6.1 在 `web-console/src/api/agent.js` 增加 `GET /api/agents`、通用 chat/历史/模型配置/取消/事件/用量封装，验证 lint/build 通过
- [x] 6.2 新增 `AgentView.vue` 与 `/agents/:name?` 路由、顶栏入口，复用 `useConversation`，验证 `npm run build` 通过
- [x] 6.3 扩展 `SessionModelControls` 支持通用 agent 路径，验证旧 chat/resume 页面行为不变
- [x] 6.4 实现 agent 下拉与按 agent 隔离的 localStorage 会话恢复，验证切换 agent 不串会话
- [x] 6.5 前端构建产物在 nginx/compose 下可访问，验证 `docker compose up -d --build` 后 `/agents` 页面可打开

## 7. 集成、回归与发布

- [x] 7.1 在独立 PostgreSQL 上运行完整 `uv run pytest`，验证现有 219 个用例与新增用例全部通过
- [x] 7.2 跑通三条真实链路：general agent 调用Tool Bridge工具、resume 的 `suggested_actions`、取消运行后事件与消息一致
- [x] 7.3 在 compose 多 worker 环境做冒烟：同会话并发返回 409、跨 worker 取消生效、事件可回放
- [x] 7.4 重新导出 requirements、重建镜像、`docker compose up -d --build`，验证健康检查与 `/api/agents` 可用
- [x] 7.5 更新根 README、`agent` 文档与架构图（agent 运行时、事件、工作区、编排、环境变量），验证文档命令可执行
- [x] 7.6 记录镜像体积、冷启动与一次工具循环的延迟，必要时调整延迟导入、超时与 healthcheck
- [x] 7.7 做一次安全与代码复查（凭据不落库/不日志、默认关闭、路径逃逸、工具权限），验证问题清单关闭

## Workflow follow-up

- 按项目评审要求完成变更归档。
