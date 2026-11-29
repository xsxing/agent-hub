# Proposal

## Why

Agent Runtime目前是两套写死的 agent 流程（日常聊天与简历助手）：提示词、工具定义、工具循环、错误处理分散在 `chat_agent.py`、`resume_agent.py`、`deepseek.py`、`mcp_tools.py` 中。新增一种 agent 需要复制并修改循环代码，缺少统一的工具抽象、事件模型、会话恢复、工作区工具与多 agent 编排能力。

参考 OpenHands 的 custom agent 模式（Agent = 模型 + 工具集 + 系统提示词 + 会话事件循环），在**不引入 openhands-sdk** 的前提下自研一套轻量但完整的 agent 框架：把现有 chat / resume 迁移为声明式 preset，并补齐事件持久化、模型网关、工作区工具、多 agent 编排，为后续新增 agent 提供统一入口。

## What Changes

- 新增声明式 agent 运行时：`AgentSpec`（名称、系统提示词、工具集、循环上限、温度、历史窗口）、`ToolSpec`、通用工具循环、`Action / Observation / Event / AgentResult` 模型（pydantic v2）。
- 新增工具注册与发现：静态工具源（现有简历工具）与 MCP 动态工具源（经Tool Bridge `GET /api/tools` 发现）；保留“工具调用经Tool Bridge”的默认链路，`fastmcp` 作为可选直连Hub Server `/mcp` 的工具源。
- 新增模型网关：用 `litellm` 统一 DeepSeek / GLM / 自定义 OpenAI 兼容供应商，映射现有 provider 预设、模型与会话级 `reasoning_effort` 覆盖；采集 token、成本与耗时指标。
- 新增事件持久化：完整记录 user / assistant / action / observation / error / finish 事件（新表 `agent_events`）；抽象 `FileStore` 并提供 PostgreSQL 与本地文件实现；支持会话恢复、回放、取消，适配多 worker。
- 新增工作区与内置工具：每会话独立 workspace（目录隔离、路径越界防护、配额与清理）；`TerminalTool`、`FileEditorTool`、`GlobTool`、`GrepTool`；默认关闭，管理员显式开启，提供命令白名单、超时与 cwd jail。
- 新增多 agent 编排：Planner / Executor 两阶段 preset，`delegate` / `handoff` 工具，多 agent 会话与事件归属。
- 新增统一 API：`GET /api/agents`、`POST /api/agents/<name>/chat`、消息历史与会话级模型配置端点；现有 `/api/chat`、`/api/resume/chat` 等端点保持兼容，内部转调新运行时。
- 新增 agent 注册表与 presets：`chat`、`resume`、`general`（全量 MCP 工具动态发现），以及 `planner` / `executor` 编排 preset。
- 前端新增 agent 选择入口与通用对话页（保留现有聊天 / 简历页）。
- 依赖新增：`litellm`、`fastmcp`、`pydantic`。不新增 `openhands-sdk`。
- 数据库：新增 `agent_events` 表（Alembic 迁移）；现有 `sessions` / `messages` 结构不变，两库数据不迁移。

## Capabilities

### New Capabilities

- `agent-runtime`: 声明式 AgentSpec、ToolSpec、pydantic Action/Observation/Event 模型、通用工具循环、agent 注册表与 presets、统一 API 与旧端点兼容。
- `agent-llm-gateway`: 基于 litellm 的模型网关，供应商/模型/思考等级映射、会话覆盖、错误分类与 token/成本/耗时指标。
- `agent-persistence`: 完整事件存储、FileStore 抽象（PostgreSQL / 本地文件）、会话恢复与回放、取消、多 worker 一致性。
- `agent-workspace`: 每会话工作区隔离、路径安全、配额与清理，以及 Terminal / FileEditor / Glob / Grep 内置工具与默认关闭策略。
- `agent-orchestration`: Planner / Executor 两阶段 preset、delegate / handoff 工具、多 agent 会话与事件归属。

### Modified Capabilities

- 无。现有 `resume-suggested-actions` 的接口与行为保持不变，仅改由新运行时的事件推导；实现细节变化不构成 spec 级需求变更。

## Impact

- 代码：`agent-runtime/agent_runtime/` 大幅重构（新增 runtime / tools / presets / persistence / workspace / orchestration 模块；`chat_agent.py`、`resume_agent.py` 退化为兼容薄层）；`agent-runtime/agent_runtime/app.py` 端点泛化；`agent-runtime/agent_runtime/models.py` 与 Alembic 新增事件表。
- 依赖：`agent-runtime/pyproject.toml` 新增 `litellm`、`fastmcp`、`pydantic`；`uv.lock` 与 `agent-runtime/requirements.txt` 重新生成；`agent-runtime/Dockerfile` 镜像体积与启动时间增加，健康检查与 gunicorn 超时需复核。
- 基础设施：`deploy/docker-compose.yml` 可能新增 workspace 卷与管理员开关环境变量；多 worker 下事件存储与工作区需要一致性策略。
- 前端：`web-console/src` 新增 agent 选择/通用对话入口与 API 封装；现有聊天、简历页面保持可用。
- 测试：现有 219 个用例需保持通过；新增运行时、工具、持久化、工作区安全、编排与端到端用例。Terminal / FileEditor 必须包含安全测试并在默认配置下不可用。
- 兼容性：现有 HTTP 接口、JWT 透传、经Tool Bridge调用工具的默认路径不变；新增能力通过新端点与开关启用。
