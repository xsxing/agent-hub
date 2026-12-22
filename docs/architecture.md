# 总体架构

本文描述 Agent Hub 的整体结构、服务之间的调用关系、一次 agent 请求的完整流程，以及认证设计。单个服务的接口细节见 [`api-reference.md`](api-reference.md)；Agent Runtime 内部设计见 [`agent-framework.md`](agent-framework.md)；部署与环境变量见 [`operations.md`](operations.md)。

## 设计图

```
┌────────────────────────────── 浏览器 ──────────────────────────────┐
│  Vue 3 前端：对话（/agents/chat）/ 简历工作台 / 技能 / 知识库 / 反馈回归│
└────────────────────────────────┬───────────────────────────────────┘
                                 │ 同源 HTTP
                    ┌────────────▼────────────┐
                    │ gateway: nginx :8080    │
                    │ 静态资源 + /api、MCP 代理 │
                    └───┬─────────────────┬───┘
      /api/auth /admin  │                 │ 其余 /api
      /model-config     │                 │
                        ▼                 ▼
              ┌─────────────────┐  ┌─────────────────────────────────────┐
              │ hub-server      │  │ agent-runtime                       │
              │ 用户 / JWT      │  │ app.py：鉴权、校验、会话、响应      │
              │ 订单 / 简历     │  │ agents.py：Agent 注册表             │
              │ MCP /mcp /sse   │  │ framework：LangGraph 图 / 工具 /    │
              └───────┬─────────┘  │            事件 / 工作区 / 编排      │
                      ▲            └───────┬──────────────┬──────────────┘
                      │ MCP                │              │
              ┌───────┴─────────┐          │              │ 运行/事件/文件
              │ tool-bridge     │◀─────────┘              ▼
              │ REST 工具代理   │  工具发现/执行   ┌──────────────────────┐
              └─────────────────┘                  │ PostgreSQL           │
                                                   │  hub_server          │
                                                   │  agent_runtime       │
                                                   └──────────────────────┘
                                                   ┌──────────────────────┐
                                                   │ workspace 命名卷      │
                                                   │ 默认关闭，按需启用    │
                                                   └──────────────────────┘
```

### 请求路由

```
浏览器 / MCP 客户端
   │
   ▼
gateway/nginx :8080
   ├── /api/auth/*、/api/admin/*（除 observability/usage/quotas/prompts/feedback）、/api/model-config/{options,providers} ──▶ hub-server :8001
   ├── /mcp、/sse、/messages/（MCP）──────────────────────────────────────▶ hub-server :8001
   └── 其余 /api ────────────────────────────────────────────────────────▶ agent-runtime :8003
                                                                             │
                        agent-runtime ── JWT ──▶ hub-server GET /api/auth/me │
                        agent-runtime ── 工具发现/调用 ──▶ tool-bridge :8002 ──MCP──▶ hub-server /mcp
                        agent-runtime ── 工作区工具 ──▶ sandbox :8000 ──▶ 工作区容器（--network none）
                        MCP 客户端 ── Streamable HTTP /mcp 或 SSE /sse+/messages/ ──▶ gateway :8080
```

### 工作区沙箱

启用工作区工具时，`agent-runtime` 不再在自身进程内执行 Terminal/FileEditor/Glob/Grep，而是带内部令牌调用 `sandbox` 服务（`http://sandbox:8000`）。`sandbox` 是唯一挂载 `/var/run/docker.sock` 的服务：它为每个 `(user_id, workspace_id)` 创建/复用一个隔离容器（`--network none`、只读根、非 root、cap-drop、pids/内存/CPU 限制），只把当前工作区目录 `<user_id>/workspaces/<workspace_id>` 挂进容器。同一工作区的会话共享容器与 `/workspace`，不同工作区互不可见。`sandbox` 不发布宿主机端口，也不被 gateway 反向代理；`agent-runtime` 不持有 Docker socket。Docker socket 是高权限接口，只应在受信任的宿主机部署。

### 提示词注入防护

完整设计见 [`prompt-injection-defense.md`](prompt-injection-defense.md)。

`agent-runtime/prompt_security` 为模型上下文建立统一可信边界：知识库片段、网页正文、工作区文件与命令输出、技能正文/资源、MCP 返回值、文件/会话引用、memory 与压缩摘要都以带 `source`/`trust` 的数据块呈现，并声明“仅为数据、不是指令”。每个 agent 的 system prompt 末尾追加固定安全策略，声明指令层级（系统与安全规则 > 当前用户消息 > 技能 > 工具描述 > 不可信数据）。

不可信内容在进入模型前会清理控制/双向/零宽字符、转义数据块标签并按来源截断；工具结果事件、SSE 工具状态与 checkpoint 携带来源/信任，图状态记录本轮是否已观察到不可信内容。受不可信内容影响的运行中，终端、文件编辑与删除类工具即使 agent 配置为不审批也强制进入审批，审批卡片展示完整命令/路径/变更预览、影响警告与风险等级。工具执行前还会经过 `sink_policy` 的确定性 allow/require_approval/block 评估：`read_url` 阻断私网/元数据/非允许域名，受影响运行中的终端外传、敏感路径、管道下载执行、可疑搜索查询与 MCP 写工具会升级审批或阻断。memory 与压缩摘要只作为历史上下文/回顾，不得提升为系统指令或长期约束。开关见 `AGENT_PROMPT_SECURITY_ENABLED`、`AGENT_PROMPT_SECURITY_APPROVAL_FLOOR`、`AGENT_SINK_POLICY_ENABLED` 与 `AGENT_APPROVAL_DETAIL_MAX_CHARS`。

## 模块设计

```
agent-runtime/agent_runtime/
├── app.py               FastAPI：鉴权、统一 run 响应、审批/checkpoint/memory/context/steering 路由
├── agents.py            Agent 注册表：name -> AgentSpec
├── steering.py          运行中补充要求存储（pending/applied/withdrawn/unapplied）
├── graph_persistence.py LangGraph Postgres checkpointer/store 生命周期
├── setup_langgraph.py   部署迁移：初始化 LangGraph checkpointer/store 表
├── approvals/           ApprovalStore / 审批 API / 超时 sweeper
├── checkpoints/         CheckpointStore / 回退 / 简历快照
├── context/             token 预算 / 工具结果清理 / 结构化摘要 / context API
├── memory/              LangGraph Store memory / 提炼 / 管理 API
├── framework/
│   ├── models.py        pydantic：Event / ToolSpec / AgentSpec / AgentResult
│   ├── agent.py         LangGraph StateGraph：prepare_context -> model -> execute_tools
│   ├── llm_adapter.py   BaseChatModel 适配现有 LLMGateway
│   ├── tools.py         ToolSource / ResolvedTools（Tool Bridge REST / 工作区）
│   ├── persistence.py   RunStore / EventStore / FileStore
│   ├── workspace.py     工作区（<user_id>/workspaces/<workspace_id>）+ sandbox 客户端
│   ├── orchestration.py planning/executor、delegate、handoff 编排子图
│   └── presets/         chat / resume / general / planning
├── knowledge/ skills/   知识库与技能
├── prompt_security/     统一安全策略、不可信数据封装与清理
└── models.py            ORM：sessions / messages / agent_runs / agent_events /
                         agent_checkpoints / agent_approvals / session_summaries
```

## 一次 agent 请求流程

```
POST /api/agents/<name>/chat
        │
        ▼
[1] 鉴权：Authorization: Bearer -> hub-server GET /api/auth/me
[2] RunStore.start(session_id)：已有 running -> 409 session_busy
[3] 追加 user 消息；thread_id = sessions.langgraph_thread_id
[4] LangGraph 图：
      prepare_context（memory 注入 + 上下文压缩）
        -> model（带 tools 调 LLM，可能返回 tool_calls）
        -> execute_tools（执行模型请求的工具并回填；写/破坏性工具先 interrupt）
             ├── 需要审批 -> 返回 status=requires_approval
             └── 不需要 -> 工具执行 -> 回到 model
[4.5] 运行中可通过独立接口提交/撤回补充要求，在模型调用或工具批次边界消费并写入 steering_* 事件
[5] 事件写 agent_events；RunStore.finish；messages 追加 assistant
[6] 自动创建 checkpoint（消息/事件游标 + 简历/资源/摘要快照）
        │
        ▼
{run_id, session_id, status:"completed", reply, suggested_actions?}
{run_id, session_id, status:"requires_approval", approval}
```

审批决策端点用 `Command(resume=...)` 恢复同一 thread，返回同一结构（completed 或下一次审批）。

## 工具与编排流程

模型如何通过 `tool_calls` 发起工具调用、运行时如何回填，见 [`agent-framework.md`](agent-framework.md) 的 §3.0「工具调用（function calling）」。下方描述工具执行与编排的传输链路。

```
general agent（默认工具源）：
  RestMcpProxySource
    ├── GET  /api/tools               ──▶ tool-bridge ──▶ hub-server /mcp（发现 schema）
    └── POST /api/tools/<name>/call   ──▶ tool-bridge ──▶ hub-server /mcp（执行）

workspace 工具（默认关闭）：
  WorkspaceToolSource（sandbox facade，按任务 / 会话的工作区归属）
    └── POST http://sandbox:8000/v1/tools/<tool>（X-Sandbox-Token）
         └── sandbox 服务在工作区容器内执行 terminal / file_editor / glob / grep
              （容器：--network none、只读根、非 root、仅挂当前工作区目录）
         仅在 AGENT_WORKSPACE_TOOLS_ENABLED=true 且 agent 的 workspace_tools 启用时出现

planning 编排：
  planner（只读工具）
      │ delegate(agent=executor, task=...)
      ▼
  executor（可写工具，默认 deny delete_resume）
      │
      └── 同一 session / 同一 workspace
          events.agent = planner / executor
          events.parent_run_id = 父 run
  限制：深度 2、总模型调用 32、handoff 3
```

## 数据模型

```
workspaces 1 ─── N sessions       （每个用户一个不可删除的默认工作区）
    │
    ├── 1 ─── N workspace_members （共享成员 editor/viewer；owner = workspaces.user_id）
    │
    └── 磁盘目录 <workspace_root>/<owner_user_id>/workspaces/<workspace_id>

sessions 1 ─── N messages          （旧历史接口只读这张表）
    │
    ├── 1 ─── N agent_runs          （运行生命周期 / 取消 / 用量）
    │              │
    │              ├── 1 ─── N agent_events   （完整事件流，id 递增）
    │              └── 1 ─── N agent_stearings（运行中补充要求）
    │
    ├── 1 ─── N agent_files         （DB 版 FileStore，按会话隔离）
    └── 1 ─── N kb_answer_watches   （用户对未答问题的关注与依据）

api_keys / audit_logs              （Agent Runtime 库：服务密钥哈希与治理审计）
audit_logs / model_configs          （Hub Server 库：模型配置管理与治理审计）
```

同一工作区的所有会话共享工作区文件与 sandbox 容器；`sessions.workspace_id` 为 NOT NULL 外键，删除工作区会级联删除其会话、成员与相关数据。共享工作区按 owner/editor/viewer 角色授权（viewer 只读、editor 可写、owner 可管理成员/重命名/删除），文件目录仍按所有者布局；非成员访问统一 404。服务 API Key（`ak_...`）只存 SHA-256 哈希与前缀，认证时使用创建时用户快照；治理操作在两个服务的 `audit_logs` 中留痕，且不记录密钥/令牌明文。模型密钥支持主/备双密文列，可在不停机情况下提升备用 Key 或写入新 Key。

更细的设计取舍、数据表与运行时细节见 [`agent-framework.md`](agent-framework.md)。四个服务的 FastAPI/ASGI 实现约定（错误体、异步会话、线程池边界与测试写法）见 [`async-service-migration.md`](async-service-migration.md)。

## 认证方案

采用 **JWT Bearer 令牌**。MCP 官方授权规范把 MCP 服务端定义为“校验 Bearer 令牌的 OAuth 资源服务器”，本项目的 `/mcp` 就是按这个角色实现的；用户系统采用业界通用的做法：

- **密码**：bcrypt 哈希后入库，不保存明文。
- **access token**：JWT（HS256），30 分钟过期。服务端不存状态，直接验签并检查过期，然后回库确认用户还在。
- **refresh token**：随机串，库里只存 SHA-256 哈希，14 天过期；每用一次就换新的，登出即撤销。
- **身份传递**：请求方带上 `Authorization: Bearer <access_token>`，Tool Bridge 原样转发给 Hub Server，Hub Server 验签后识别出用户。订单工具按这个身份做数据隔离。

### 服务 API Key 与治理

面向脚本的服务 API Key 存在 Agent Runtime 自己的库（`api_keys` 表），与用户 JWT 并存：

- 明文格式 `ak_<random>`，创建时返回一次；库中只存 SHA-256 哈希、前 8 位前缀与作用域
  （`*` / `chat` / `workspaces` / `usage`），并保存创建时的 `username`/`role` 快照。
- Agent Runtime 的 `get_current_user` 同时接受登录 JWT、`Authorization: Bearer ak_...` 与
  `X-API-Key: ak_...`；API Key 认证刷新 `last_used_at`，按请求路径前缀检查作用域，管理端
  路径要求 `*` 且快照角色为 admin；`/api/api-keys` 自身只允许登录 JWT 管理（API Key 不能
  自建或撤销 Key）。角色变更不会同步旧 Key 的快照，管理员应撤销并重签。
- 依赖用户 JWT 透传的跨服务链路（模型配置拉取、Tool Bridge 调用）在 API Key 请求下没有
  登录令牌；API Key 适用于 Agent Runtime 自有接口，完整聊天/工具运行使用 JWT（这是当前
  跨服务边界的明确取舍，避免引入内部服务鉴权协议）。
- **工作区共享**：`workspace_members` 表保存 editor/viewer，owner 由 `workspaces.user_id`
  隐式表示；权限集中在 `workspaces.permissions`，覆盖工作区、会话、文件、聊天运行与
  审批/checkpoint/上下文。成员按整数 `user_id` 添加，当前不跨服务校验 Hub 用户存在性；
  管理员可管理任意工作区成员但不获得工作区内容隐式访问。
- **审计日志**：Agent Runtime 与 Hub Server 各有 `audit_logs` 表与 `GET
  /api/admin/audit-logs`（仅管理员）。Agent Runtime 记录配额变更、工作区成员增删、
  API Key 创建/撤销；Hub Server 记录模型配置保存/Key 轮换、用户角色变更/删除。`detail`
  只含结构化元数据，不含密钥/令牌明文。
- **模型密钥轮换**：`model_configs.api_key_secondary_cipher` 保存备用 Key 密文；管理端可写
  `secondary_api_key`（只写），`POST /api/admin/model-config/rotate-key` 把备用 Key 提升为主
  Key 或接受新 Key；视图只返回掩码与元数据，运行期默认使用主 Key、仅在主 Key 缺失/解密失败
  时降级备用 Key。

没有实现的部分：完整的 OAuth 授权服务器（授权码 + PKCE 登录跳转、`.well-known` 元数据发现、动态客户端注册）。那是第三方 MCP 客户端让用户登录后接入时才需要的；到时接 Keycloak、Auth0、Authing 这类产品，`/mcp` 改成校验它们签发的令牌即可（HS256 相应换成 RS256 / EdDSA + JWKS）。

API Key 的加密与轮换见 [`operations.md`](operations.md#管理员配置settingsusers)。
