# LangGraph agent 运行时（Agent Runtime）

Agent Runtime 使用 LangGraph `StateGraph` 作为统一执行模型：agent 由
**系统提示词 + 工具集 + 模型配置**声明，图状态由 Postgres checkpointer 持久化；
运行时负责模型/工具节点、审批 interrupt/resume、checkpoint/回退、memory、
上下文压缩与编排。

## 1. 分层

```
agent-runtime/agent_runtime/
├── framework/
│   ├── models.py         pydantic: Event / ToolSpec / AgentSpec / AgentResult / ApprovalPolicy
│   ├── agent.py          LangGraph StateGraph：prepare_context -> model -> execute_tools
│   ├── llm_adapter.py    BaseChatModel 适配现有 LLMGateway
│   ├── tools.py          ToolSource 协议、静态/REST 工具源、绑定解析
│   ├── persistence.py    RunStore / EventStore / FileStore / 过期清理
│   ├── workspace.py      工作区（<user_id>/workspaces/<workspace_id>）+ sandbox 客户端
│   ├── orchestration.py  delegate / handoff / planner-executor 编排子图
│   └── presets/          chat / resume / general / planning
├── approvals/            ApprovalStore / 审批 API / 超时 sweeper / 令牌加密
├── checkpoints/          CheckpointStore / 回退 / LangGraph 状态复制 / 简历快照
├── context/              token 预算 / 工具结果清理 / 结构化摘要 / context API
├── memory/               LangGraph Store memory / 提炼 / 管理 API
├── graph_persistence.py  checkpointer/store 生命周期
├── setup_langgraph.py    部署迁移：初始化 LangGraph checkpointer/store 表
├── skills/               用户上传技能：包解析 / 存储 / 提示词 / load_skill 工具
├── knowledge/            知识库/RAG：jobs 任务 / 入库 / pgvector 检索 / search_knowledge
├── kb_worker.py          异步入库 worker（python -m agent_runtime.kb_worker）
├── agents.py             AGENTS 注册表
└── app.py                FastAPI 端点（统一 run 响应 + 新能力路由）
```

## 2. Agent 注册表与 preset

| name | 工具 | 说明 |
|---|---|---|
| `chat` | 无（绑定知识库/技能后追加 `search_knowledge` / `load_skill`） | 日常聊天，多轮上下文；支持会话知识库与技能 |
| `resume` | `save_resume` / `list_resumes`（静态 schema）；绑定后追加知识库/技能工具 | 简历助手，返回 `suggested_actions`；支持会话知识库与技能 |
| `general` | Tool Bridge动态发现的全部 MCP 工具，默认 deny `delete_resume`；支持会话技能与知识库 | 通用助手 |
| `planner` | 只读：`list_resumes` / `get_resume` | 产出计划 |
| `executor` | Tool Bridge工具，默认 deny `delete_resume` | 按计划执行 |
| `planning` | 只读工具 + `delegate` / `handoff` | 先规划再交给 executor |

新增 agent 只需在 `framework/presets/` 写一个 `AgentSpec` 并加入 `agents.py`，
不用复制循环代码。

## 3. 运行流程

### 3.1 一次 agent 请求

```
POST /api/agents/<name>/chat
        │
        ▼
[1] 鉴权：Authorization: Bearer -> server GET /api/auth/me
        │
        ▼
[2] 校验 body / agent 是否存在 / session 是否属于当前用户
        │
        ▼
[3] RunStore.start(session_id)
        ├── 已有 running ──▶ 409 session_busy
        └── 超过 15 分钟的遗留 running 自动置为 error
        │
        ▼
[4] 追加本次 user 消息；thread_id = sessions.langgraph_thread_id
        │
        ▼
[5] LangGraph StateGraph：
        prepare_context（memory 注入 + 上下文压缩）
          -> model（LLMGateway 适配器）
          -> execute_tools（写/破坏性工具先 interrupt）
               ├── 需要审批 -> 返回 status=requires_approval
               └── 不需要 -> 执行工具 -> 回到 model
        │
        ▼
[6] 每条事件写 agent_events；RunStore.finish(status, metrics)
        │
        ▼
[7] messages 追加 assistant；resume 追加 suggested_actions
        │
        ▼
[8] 自动创建 checkpoint（消息/事件游标 + 简历/资源/摘要快照）
        │
        ▼
{run_id, session_id, status:"completed", reply, suggested_actions?}
{run_id, session_id, status:"requires_approval", approval}
```

审批决策端点用 `Command(resume=...)` 恢复同一 thread，返回同一结构；超时按拒绝恢复图。

- 工具调用统一经 Tool Bridge `POST /api/tools/<name>/call`。
- 业务失败用 `Observation(ok=False)` 回填，不抛异常；传输/认证失败向上抛，
  应用层映射 502/401。
- 取消：`POST /api/agents/<name>/chat/<sid>/cancel` 写
  `agent_runs.cancel_requested`；运行循环在每个模型/工具步骤前查库。

### 3.2 工具调用链路

```
general agent（默认工具源）：
  RestMcpProxySource
    ├── GET  /api/tools               ──▶ client ──▶ server /mcp（发现 schema）
    └── POST /api/tools/<name>/call   ──▶ client ──▶ server /mcp（执行）

resume agent：
  StaticToolSource
    └── save_resume / list_resumes ──▶ client REST ──▶ server /mcp

workspace 工具（默认关闭）：
  WorkspaceToolSource（sandbox facade）
    └── POST http://sandbox:8000/v1/tools/<tool>（X-Sandbox-Token）
         └── sandbox 服务在工作区容器内执行 terminal / file_editor / glob / grep
              （--network none、只读根、非 root、仅挂当前工作区目录）
        只在 AGENT_WORKSPACE_TOOLS_ENABLED=true 且 preset 的 workspace_tools 启用时出现
```

Hub Server 的 `/mcp` 是标准 MCP 服务端（`hub_server.asgi:app`，uvicorn）：同时提供
Streamable HTTP（`/mcp`）与 SSE（`/sse` + `/messages/`），除 tools 外还有 resources
（`agent-hub://health`、`agent-hub://users/me`、`agent-hub://orders/{id}`、
`agent-hub://resumes/{id}`）、prompts（`summarize-orders`、`improve-resume`）与
`progressToken` 进度通知。gateway 把 `/mcp`、`/sse`、`/messages/` 转给 Hub Server
（关闭缓冲、长读超时）。

Tool Bridge 的 `McpClient` 异步方法（`list_tools` / `call_tool`）在进程内复用 MCP 会话：
按 `(MCP URL, sha256(token))` 缓存已初始化的 `ClientSession`，每 token 默认一个、串行执行，
空闲 TTL 或认证/网络/协议错误后关闭并在下次调用重建，不自动重试。会话池原生 async，
不再需要后台事件循环线程。每个 uvicorn worker 独立一个池，总连接数约为
`workers × MCP_POOL_MAX_SESSIONS`。

| 变量 | 默认 | 说明 |
|---|---|---|
| `MCP_POOL_MAX_SESSIONS` | `100` | 单 worker 会话池上限；`0` = 关闭复用（每次新建） |
| `MCP_POOL_IDLE_SECONDS` | `300` | 空闲会话回收秒数 |
| `MCP_POOL_MAX_PER_TOKEN` | `1` | 每个 `(URL, token)` 的最大会话数 |

token 只以 SHA-256 哈希作为池键，不写入日志。

### 3.3 编排流程

```
planning 入口
      │
      ▼
  planner（只读工具）
      │ delegate(agent=executor, task=...)
      ▼
  executor（可写工具，默认 deny delete_resume）
      │
      └── 同一 session / 同一 workspace
          events.agent = planner / executor
          events.parent_run_id = 父 run
  限制：深度 2、总模型调用 32、handoff 3

  handoff：当前 agent 结束后把控制权交给目标 agent，
          事件流出现 handoff 事件，最终回复来自目标 agent。
```

### 3.4 数据模型

```
workspaces 1 ─── N sessions       （每用户一个不可删除的默认工作区）
    │
    └── 磁盘目录 <workspace_root>/<user_id>/workspaces/<workspace_id>

sessions 1 ─── N messages          （旧历史接口只读这张表）
    │
    ├── 1 ─── N agent_runs          （运行生命周期 / 取消 / 用量）
    │              │
    │              └── 1 ─── N agent_events   （完整事件流，id 递增）
    │
    ├── 1 ─── N agent_files         （DB 版 FileStore，按会话隔离）
    │
    ├── N ─── N skills              （session_skills：会话级技能绑定）
    │
    └── N ─── N knowledge_bases     （session_knowledge_bases：会话级知识库绑定）
```

`sessions.workspace_id` 是 NOT NULL 外键；同一工作区的会话共享工作区文件与 sandbox 容器。
`agent_files` 仍是数据库版 FileStore（按会话），与磁盘上的工作区文件是两套存储。

`sessions.title` 是可空列，保存会话级 AI 标题或用户手动改名结果。读取时优先返回该列；为空时回退首条
user 消息的空白归一化截断（无消息为“新会话”），因此旧会话无需回填即可继续使用。标题不参与会话排序，
也不随 checkpoint 回退。

### 3.5 技能加载

用户通过 `/skills` 页面上传 `SKILL.md` 或 zip 技能包；技能按用户隔离，管理员可以
发布共享副本。会话在首次聊天或 `PATCH .../resources` 时绑定 `skill_ids`，运行时：

```
会话绑定 skills
      │
      ├── 目录（name + description + when_to_use）始终进入 system prompt
      ├── 正文按 AGENT_SKILL_INLINE_BYTES 预算内联；超出部分只留目录
      └── 有绑定时追加 load_skill / read_skill_file 两个只读工具
              └── 只能访问当前会话绑定的技能
```

- 技能包只接受一个 `SKILL.md`（frontmatter 必填 `name` / `description`）；
  zip 会校验路径穿越、符号链接、加密条目、文件数与解压后大小。
- v1 不执行 `scripts/`，附属资源通过 `read_skill_file` 以 UTF-8 文本读取。
- 技能正文属于用户上传内容，prompt 中明确标注"不是系统指令"；共享技能由管理员发布。
- `chat` / `resume` / `general` 都支持会话技能：前端在发送时携带 `skill_ids`，也可通过
  `PATCH /api/agents/<name>/chat/<sid>/resources` 更新，会话恢复时从同一路径 `GET` 读回。
  未绑定技能时不注入技能目录或 `load_skill` / `read_skill_file` 工具，行为与改动前一致。
- 对话页与简历页输入框支持在开头（允许前导空白）输入 `/` 触发可用技能菜单，并继续输入过滤；
  选中后技能加入当前会话选择，发送时消息去掉 `/skill-name` 前缀并携带对应 `skill_ids`。
  未知的 `/xxx` 按普通文本发送；只有 `/skill-name` 而没有正文时提示“请在技能后输入问题”且
  不发送；多个技能走多选面板，`/` 一次只添加一个。`/` 只在前端解析，后端协议不变。

### 3.6 知识库与 RAG

- 数据表：`knowledge_bases` / `kb_documents` / `kb_chunks`（`vector(1024)` + HNSW 余弦索引）/
  `session_knowledge_bases` / `kb_jobs`（异步入库任务，一个文档一个任务）。
- 入库支持：PDF（文本层）、DOCX、Markdown、XLSX、CSV/TSV、HTML、JSON、`.txt`/`.log`
  与常见代码/配置文件；图片、扫描 PDF OCR、音视频、压缩包、邮件、旧版 `.doc`/`.xls`、
  ODT/ODS/ODP 不支持。
- 解析：PDF 按页生成 `第 N 页`，DOCX 保留标题层级与表格，Excel 按 `Sheet: <名称>` / 行，
  HTML 预清洗 script/style/iframe 后转 Markdown，JSON 校验并格式化，纯文本只接受 UTF-8。
- 入库：抽取文本 → 按标题 / 段落 / 句子切块（默认 800 字、120 重叠）→
  BGE-M3 embedding（OpenAI 兼容 `/v1/embeddings`）→ 写 `kb_chunks`。
- 异步任务：上传 `POST /api/knowledge/bases/<id>/documents/jobs` 创建 `queued` 文档 + `kb_jobs`；
  独立 `kb-worker` 用 `FOR UPDATE SKIP LOCKED` 领取，状态 `queued → running → ready/failed/cancelled`，
  写进度、attempts、error；重试复用同一任务行，取消 running 任务置 `cancel_requested` 并在下一批前清理切块。
  单次最多 10 个文件/总 20MB（可配）；同一知识库内 checksum 去重。同步单文件端点保留兼容。
- 限制：单文档 20MB / 5000 切块；PDF 500 页；Excel 50 sheet、每 sheet 2000 行/50 列；
  DOCX 20000 块；nginx 请求体 25m、代理读写超时 300s。
- 错误码：`unsupported_file_type`、`legacy_format`、`no_text`、`parse_failed`、`chunk_limit`、
  `payload_too_large`；失败文档保留 `failed` 状态与可读原因，不留部分切块。
- 检索：会话绑定 `kb_ids` → system prompt 增加知识库目录 → `search_knowledge(query, top_k?, kb_id?)`
  用余弦距离取 top-k，返回 `[n] 《文件名》§标题（片段，相似度）`，并把结构化片段写入
  `ToolResultEvent.meta.chunks`。
- 会话能力：`chat` / `resume` 与 `general` 都开启知识库。发送时携带 `kb_ids`，或通过
  `PATCH /api/agents/<name>/chat/<sid>/resources` 更新，会话恢复时从 `GET` 同一路径读回；
  未绑定知识库时不注入知识库目录或 `search_knowledge`，行为与改动前一致。
  `search_knowledge` 只能检索当前会话绑定的知识库，模型参数不能扩大范围。
- 直接检索：`POST /api/knowledge/search` 接收 `{kb_ids, query, top_k?}`（`kb_ids` 为非空字符串
  数组并去重，`query` 非空，`top_k` 1-10，默认 `AGENT_KB_SEARCH_TOP_K`），复用同一检索与
  相似度阈值，返回 `{chunks}`；每个片段含 `chunk_id`、`kb_id`、`document_id`、`filename`、
  `seq`、`heading_path`、`content`、`score`，按相似度降序；无命中返回 200 + 空数组。
- 权限：私有库仅 owner 可读写；共享库由管理员创建/发布，所有登录用户可读、可绑定。
  直接检索按 `can_read` 校验（管理员可检索任意用户的私有库）；聊天/简历会话绑定按
  `can_bind` 校验（只能绑定自己的或已发布的共享库），跨用户私有库返回 400
  `knowledge_not_available`，不泄漏库是否存在。
- **embedding 是可选依赖**：平台启动不连接、不探测、不阻塞；未配置/不可达时同步接口与直接检索
  返回 503（`embedding_not_configured` / `embedding_unavailable`），异步任务置 failed 并记录原因；
  会话内 `search_knowledge` 返回可读错误，普通对话与简历工具照常继续。
- 任务中心：`/knowledge/tasks` 支持状态/知识库/文件名筛选、limit/offset 分页、进度/错误/尝试次数、
  3s 轮询（页面隐藏暂停）、单条/批量重试/取消和跳转知识库。
- 数据库镜像使用 `pgvector/pgvector:pg17`；可选 embedding 服务见 `deploy/docker-compose.embedding.yml`。

## 4. 数据表（Alembic）

| 表 | 用途 |
|---|---|
| `workspaces` | 用户可见的一级工作区：`(user_id, name)` 唯一、部分唯一索引保证每用户一个 `is_default` |
| `agent_runs` | 运行生命周期、取消标记、用量；部分唯一索引保证单会话互斥 |
| `agent_events` | 完整事件流（user/assistant/tool_call/tool_result/error/finish/handoff，以及审批/checkpoint/压缩/memory 扩展事件） |
| `agent_checkpoints` | 产品级 checkpoint：LangGraph thread/checkpoint id、消息/事件游标与领域快照 |
| `agent_approvals` | 工具审批：pending/approved/rejected/expired/cancelled、暂停 thread、加密令牌 |
| `session_summaries` | 上下文摘要：每会话一条 active、版本与覆盖游标 |
| `agent_memory_settings` | 每用户 memory 总开关（memory 条目本身在 LangGraph Store） |
| `agent_files` | 数据库版 FileStore（按会话隔离） |
| LangGraph 自有表 | `checkpoints` / `store` 等由 `agent_runtime.setup_langgraph` 初始化 |
| `model_configs.context_window` | 模型上下文窗口（由供应商 `/models` 自动解析，取不到按已知模型/供应商预设兜底），供压缩预算使用 |
| `skills` | 用户上传技能：元数据、正文、frontmatter、私有/共享 |
| `skill_files` | 技能包附属资源（按技能隔离，二进制存储） |
| `session_skills` | 会话-技能绑定与选择顺序（`position`） |
| `knowledge_bases` | 私有/共享知识库与 embedding 模型信息 |
| `kb_documents` | 原始文档、状态（queued/ingesting/ready/failed/cancelled）与切块数 |
| `kb_jobs` | 异步入库任务：status/attempts/progress/error/cancel_requested/时间戳，document_id 唯一 |
| `kb_chunks` | 切块正文、标题路径、`vector(1024)` 向量与 HNSW 索引 |
| `session_knowledge_bases` | 会话-知识库绑定与选择顺序 |

`sessions` 额外保存 `langgraph_thread_id`、`workspace_id`（NOT NULL 外键）与 `updated_at`
（消息写入时刷新，供会话列表排序）；`messages` 只存最终 user/assistant 问答，
工具中间消息与状态只在 `agent_events` 和 LangGraph checkpointer 里。

## 5. Workspace 与内置工具

- 目录：`<AGENT_WORKSPACE_ROOT>/<user_id>/workspaces/<workspace_id>`，0700。
  同一工作区的所有会话解析到同一目录并共享文件；不同工作区/用户互不可见。
- 路径必须 resolve 后位于工作区根内；拒绝绝对路径、`..`、越界符号链接。
- 单文件 / 单工作区总字节 / 单工作区文件数有配额（作用域从旧“每会话”改为“每工作区”）。
- **默认关闭**：只有 `AGENT_WORKSPACE_TOOLS_ENABLED=true` 且 agent preset 的
  `workspace_tools=true` 时才向模型暴露；chat/resume 也按配置启用（默认仍关闭，受 sandbox 隔离与审批约束）。
- 工作区文件浏览 API 与工作区工具开关**解耦**：开关关闭时仍可列表/上传/下载/删除文件，
  只是模型看不到 Terminal/FileEditor/Glob/Grep。

### 5.1 通过 sandbox 容器执行（启用时）

启用工作区工具后，**进程内执行不再是生产执行路径**。`SandboxToolSource` 只做
facade：把 `user_id`、`workspace_id`（必填；`session_id` 仅用于审计）、工具名和参数
发给 `sandbox` 服务（`POST http://sandbox:8000/v1/tools/<tool>`，带内部
`X-Sandbox-Token`），由 sandbox 在工作区容器内执行 Terminal / FileEditor / Glob / Grep。

- 隔离单元：容器键固定为 `(user_id, workspace_id)`；同一工作区的会话复用同一容器与
  `/workspace` 挂载，不同工作区使用不同容器。**不保留旧会话作用域容器**。
- 服务与网络：sandbox 是独立 compose 服务，不发布宿主机端口，只监听 compose 网络；
  未被 gateway 反向代理。
- 容器规格：固定镜像 `agent-hub-sandbox:local`；`--network none`（无互联网、无
  compose 服务、无宿主机端口）、`--read-only` 根 + `--tmpfs /tmp`、非 root
  （1000:1000）、`--cap-drop ALL`、`no-new-privileges`，并限制 pids / 内存 / CPU /
  单次执行超时 / 输出大小。
- 文件系统：只挂当前工作区目录（`volume-subpath=<user_id>/workspaces/<workspace_id>`），
  不挂宿主目录、其他工作区目录或 Docker socket；文件工具仍拒绝 `..`、绝对路径和符号
  链接越界。
- 生命周期：按 `(user_id, workspace_id)` 复用容器；空闲超过 `SANDBOX_IDLE_SECONDS`
  回收，超过 `SANDBOX_MAX_CONTAINERS` 按 LRU 回收；容器 labels 带
  `user_id` / `workspace_id` / `session_id`，便于工作区删除与保留期清理。
- 安全边界：只有 sandbox 服务持有 `/var/run/docker.sock`（高权限，等同宿主机 Docker
  控制权），agent-runtime 不持有；Docker socket 只应在受信任的宿主机部署。
- 部署顺序：**先升级 sandbox，再升级 agent-runtime**。sandbox 要求请求携带
  `workspace_id` 且不接受旧会话作用域；滚动升级窗口内旧 agent 的工作区工具会失败，
  不会回退到进程内执行。
- 失败降级：sandbox 不可达、容器启动失败或 Docker API 出错时，工作区工具返回可读的
  `ok=false` 观察，聊天 / 知识库 / 技能主流程继续可用；**不会静默回退到进程内执行**，
  也不允许在未配置 sandbox URL 时启用工作区工具（启动失败）。

配置（compose 已注入）：

| 变量 | 服务 | 默认 | 说明 |
|---|---|---|---|
| `AGENT_WORKSPACE_TOOLS_ENABLED` | agent-runtime | `false` | 总开关；开启后走 sandbox |
| `AGENT_WORKSPACE_SANDBOX_URL` | agent-runtime | 无（compose `http://sandbox:8000`） | sandbox 内部 API 地址 |
| `AGENT_WORKSPACE_SANDBOX_TOKEN` | agent-runtime | 无 | 内部令牌，须与 `SANDBOX_TOKEN` 一致 |
| `AGENT_WORKSPACE_SANDBOX_TIMEOUT` | agent-runtime | `30` | 调用 sandbox 的 HTTP 超时（秒） |
| `SANDBOX_TOKEN` | sandbox | `change-me-in-production` | 内部服务令牌；生产必须改随机值 |
| `SANDBOX_IMAGE` | sandbox | `agent-hub-sandbox:local` | 工作区容器固定镜像 |
| `WORKSPACE_VOLUME` | sandbox | `agent-hub_agent-runtime-workspaces` | 工作区命名卷名（按 `(user_id, workspace_id)` 挂子目录） |
| `SANDBOX_MAX_CONTAINERS` | sandbox | `20` | 工作区容器上限 |
| `SANDBOX_IDLE_SECONDS` | sandbox | `900` | 空闲回收秒数 |
| `SANDBOX_MEMORY_MB` | sandbox | `256` | 每容器内存上限 |
| `SANDBOX_CPUS` | sandbox | `1` | 每容器 CPU 上限 |
| `SANDBOX_PIDS_LIMIT` | sandbox | `128` | 每容器进程数上限 |
| `SANDBOX_EXEC_TIMEOUT` | sandbox | `30` | 单次执行超时（秒） |
| `SANDBOX_OUTPUT_LIMIT` | sandbox | `65536` | 输出截断字节数 |

> 仍非 VM/Firecracker 级多租户隔离；无网络的容器无法 `curl`/`wget`/访问外部服务，
> 需要联网的操作应改用 Tool Bridge / MCP 工具。

### 5.2 存储布局、回填与旧目录下线

- 布局：`<AGENT_WORKSPACE_ROOT>/<user_id>/workspaces/<workspace_id>`；目录按需创建并设为
  0700，路径中的每一层都拒绝符号链接。
- Alembic 回填（`agent-runtime` 库）：创建 `workspaces` 与部分唯一索引；给 `sessions`
  增加可空 `workspace_id` / `updated_at`；按 `DISTINCT sessions.user_id` 插入默认工作区并
  回填已有会话；最后把 `workspace_id` 设为 NOT NULL 并加 FK/索引。升级后旧会话继续对话，
  历史消息保留。
- **旧按会话目录不迁移、不读取**：本变更不把 `<root>/<user_id>/<session_id>/` 复制到新布局，
  新版本也不提供兼容读取路径；升级后这些旧文件不属于任何工作区。仓库**不存在**
  `migrate_legacy_workspaces` 之类的迁移脚本，也没有 `legacy/<session_id>/` 目录约定。
- 运维处理：升级前备份数据库与工作区命名卷；确认不再需要旧文件后，由运维手动备份/删除旧目录。
  保留清理脚本不会删除仍存在的用户工作区。
- 回滚：回滚应用并执行 Alembic downgrade（删除 `sessions.workspace_id` 与 `workspaces`）；
  旧按会话目录未被改动，回滚后仍按旧路径存在；新工作区目录可保留或由清理脚本回收孤儿。

## 6. 编排

- `delegate`：同一会话/工作区启动子运行，子事件带 `parent_run_id`，结果作为
  observation 回填父 agent。
- `handoff`：当前 agent 结束后把控制权交给目标 agent。
- 限制：深度 2、单次总模型调用 32、handoff 3 次；超限返回错误观察或
  `loop_cap`。

## 7. 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `AGENT_WORKSPACE_ROOT` | `/tmp/agent-hub-workspaces` | 工作区根目录，布局 `<user_id>/workspaces/<workspace_id>`；compose 挂卷 |
| `AGENT_WORKSPACE_TOOLS_ENABLED` | `false` | 工作区工具总开关；开启后由 sandbox 工作区容器执行 |
| `AGENT_WORKSPACE_SANDBOX_URL` | 无（compose `http://sandbox:8000`） | sandbox 内部工具 API 地址；启用工作区工具时必填 |
| `AGENT_WORKSPACE_SANDBOX_TOKEN` | 无 | 内部服务令牌，须与 sandbox 的 `SANDBOX_TOKEN` 一致 |
| `AGENT_WORKSPACE_SANDBOX_TIMEOUT` | `30` | 调用 sandbox 的 HTTP 超时（秒） |
| `AGENT_RETENTION_DAYS` | `30` | 运行/事件/文件/过期会话数据保留天数；不删除仍存在的用户工作区 |
| `AGENT_MAX_FILE_BYTES` | `1048576` | 单文件上限 |
| `AGENT_MAX_WORKSPACE_BYTES` | `20971520` | 单工作区总量上限 |
| `AGENT_MAX_WORKSPACE_FILES` | `1000` | 单工作区文件数上限 |
| `AGENT_TERMINAL_TIMEOUT` | `30` | 终端命令超时秒数 |
| `AGENT_TERMINAL_OUTPUT_LIMIT` | `65536` | 终端输出截断字节数 |
| `AGENT_TOOL_CACHE_TTL` | `60` | 工具发现缓存秒数 |
| `AGENT_MAX_DELEGATE_DEPTH` | `2` | delegate 最大深度 |
| `AGENT_MAX_TOTAL_LLM_CALLS` | `32` | 单次编排总模型调用上限 |
| `AGENT_MAX_HANDOFFS` | `3` | 单次编排 handoff 上限 |
| `AGENT_SESSION_TITLE_ENABLED` | `true` | 首轮成功运行后是否用当前模型自动生成会话标题；关闭时不调用标题模型，回退与手动改名仍可用 |
| `AGENT_SESSION_TITLE_MAX_CHARS` | `30` | 自动生成标题的最大字符数（≥1）；手动改名固定允许 trim 后 1..80 字符 |
| `AGENT_SESSION_TITLE_TIMEOUT` | `10` | 标题生成调用的超时秒数（≥1）；超时/失败保留首条消息回退，不返回 5xx |
| `AGENT_MAX_SESSION_SKILLS` | `10` | 单会话最多绑定技能数 |
| `AGENT_SKILL_INLINE_BYTES` | `16384` | 技能正文内联 prompt 的字节预算；`0` = 全部按需 `load_skill` |
| `AGENT_SKILL_BODY_BYTES` | `65536` | 单个 SKILL.md 正文上限 |
| `AGENT_SKILL_MAX_PACKAGE_BYTES` | `5242880` | 技能包（zip）上限 |
| `AGENT_SKILL_MAX_FILE_BYTES` | `1048576` | 技能包单文件上限 |
| `AGENT_SKILL_MAX_FILES` | `50` | 技能包文件数上限 |
| `AGENT_SKILL_MAX_UNCOMPRESSED_BYTES` | `10485760` | 技能包解压后总大小上限 |
| `AGENT_EMBEDDING_BASE_URL` | 空 | 可选 embedding 服务地址（如 `http://ollama:11434/v1`）；空 = 知识库不可用，但启动不阻塞 |
| `AGENT_EMBEDDING_API_KEY` | 空 | embedding API Key（Ollama 不需要） |
| `AGENT_EMBEDDING_MODEL` | `bge-m3` | embedding 模型名 |
| `AGENT_EMBEDDING_DIM` | `1024` | BGE-M3 向量维度 |
| `AGENT_EMBEDDING_TIMEOUT` | `180` | 单次 embedding 超时（首次冷启动可能几十秒） |
| `AGENT_EMBEDDING_BATCH_SIZE` | `32` | 入库时每批文本数 |
| `AGENT_MAX_SESSION_KBS` | `5` | 单会话最多绑定知识库数 |
| `AGENT_KB_CHUNK_CHARS` | `800` | 切块字符数 |
| `AGENT_KB_CHUNK_OVERLAP` | `120` | 硬切重叠字符数 |
| `AGENT_KB_SEARCH_TOP_K` | `5` | 默认检索片段数 |
| `AGENT_KB_SEARCH_MIN_SCORE` | `0.2` | 余弦相似度阈值 |
| `AGENT_KB_MAX_DOCUMENT_BYTES` | `20971520` | 单文档上限（20MB） |
| `AGENT_KB_MAX_CHUNKS` | `5000` | 单文档切块上限 |
| `AGENT_KB_PDF_MAX_PAGES` | `500` | PDF 页数上限 |
| `AGENT_KB_SHEET_MAX_ROWS` | `2000` | 每 sheet / 表格行数上限 |
| `AGENT_KB_SHEET_MAX_COLS` | `50` | 每行/列上限 |
| `AGENT_KB_MAX_SHEETS` | `50` | 单工作簿 sheet 数上限 |
| `AGENT_KB_DOCX_MAX_BLOCKS` | `20000` | Word 段落/表格块上限 |
| `AGENT_KB_BATCH_MAX_FILES` | `10` | 单次异步入库最多文件数 |
| `AGENT_KB_BATCH_MAX_BYTES` | `20971520` | 单次异步入库总字节上限（20MB） |
| `AGENT_KB_WORKER_POLL_SECONDS` | `2` | worker 空队列轮询间隔 |
| `AGENT_KB_JOB_STALE_SECONDS` | `1800` | running 任务超过该秒数视为超时并失败 |

## 8. API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/agents` | 列出启用 agent、工具名与 `capabilities`（如 `skills`） |
| POST | `/api/agents/<name>/chat` | `{message, session_id?, workspace_id?, skill_ids?, kb_ids?}`；新会话缺省落默认工作区，已有会话的 `workspace_id` 必须一致 |
| GET | `/api/agents/<name>/chat/<sid>` | 会话元数据 `{session_id, agent, workspace_id, title, created_at, updated_at}`；`title` 优先为已存标题，缺失时回退首条用户消息 |
| PATCH | `/api/agents/<name>/chat/<sid>/workspace` | 移动会话到自己的工作区 `{workspace_id}` |
| PATCH | `/api/agents/<name>/chat/<sid>/title` | 手动重命名会话标题 `{title}`；trim 后 1..80 字符，非法 400 `invalid_title`，跨用户/不存在 404 |
| GET | `/api/agents/<name>/chat/<sid>/messages` | 消息历史 |
| GET/PATCH | `/api/agents/<name>/chat/<sid>/model-config` | 会话级模型覆盖 |
| GET/PATCH | `/api/agents/<name>/chat/<sid>/resources` | 会话级资源绑定 `{skill_ids?, kb_ids?}` |
| POST | `/api/agents/<name>/chat/<sid>/cancel` | 取消当前运行 |
| GET | `/api/agents/<name>/chat/<sid>/events?after_id=&limit=` | 事件回放 |
| GET | `/api/agents/<name>/chat/<sid>/usage` | 用量聚合 |
| GET/POST | `/api/skills` | 技能列表 / 上传 `SKILL.md` 或 zip |
| GET/PATCH/DELETE | `/api/skills/<id>` | 详情 / 元数据 / 删除 |
| GET | `/api/skills/<id>/files/<path>` | 读取 UTF-8 附属资源 |
| POST | `/api/skills/<id>/publish` | 管理员发布共享副本 |
| POST | `/api/skills/<id>/fork` | 把共享技能复制为私有 |
| GET/POST | `/api/knowledge/bases` | 知识库列表 / 创建（管理员可建共享） |
| GET/PATCH/DELETE | `/api/knowledge/bases/<id>` | 详情（含文档）/ 改名与启停 / 删除 |
| POST | `/api/knowledge/bases/<id>/documents/jobs` | 异步多文件上传（multipart `files`），返回 202 `{jobs, skipped}` |
| POST | `/api/knowledge/bases/<id>/documents` | 兼容同步单文件上传，立即切块 + embedding |
| DELETE | `/api/knowledge/bases/<id>/documents/<doc_id>` | 删除文档与切块 |
| GET | `/api/knowledge/jobs` | 任务列表，支持 status/kb_id/q/limit/offset，返回总数 |
| GET | `/api/knowledge/jobs/<job_id>` | 任务详情（进度、切块数、attempts、error、cancel_requested） |
| POST | `/api/knowledge/jobs/<job_id>/retry` | 失败/取消任务重试，其他状态 409 |
| POST | `/api/knowledge/jobs/<job_id>/cancel` | queued 直接取消；running 请求取消；终态 409 |
| POST | `/api/knowledge/bases/<id>/publish` | 管理员发布共享 |
| POST | `/api/knowledge/search` | 直接检索可读知识库 `{kb_ids, query, top_k?}`，返回 `{chunks}`；需 `can_read`，embedding 不可用返回 503 |
| GET | `/api/knowledge/status` | embedding 是否配置（不发起网络请求） |

`chat` / `resume` 现已开启知识库与技能：统一入口 `POST /api/agents/<name>/chat` 接受
`kb_ids` / `skill_ids`；旧的 `/api/chat`、`/api/resume/chat` 已移除。

### 工作区接口

所有接口要求 Bearer 令牌，并按工作区所有者隔离；跨用户或不存在统一 404（不泄漏存在性）。
**管理员不因管理员身份获得他人私有工作区或其文件的隐式访问**。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/workspaces` | 工作区列表，含 `is_default`、`session_count`、`bytes`、`file_count`；首次调用懒创建默认工作区 |
| POST | `/api/workspaces` | 创建 `{name}`，名称在用户内大小写不敏感唯一 |
| PATCH | `/api/workspaces/<id>` | 重命名 `{name}`；默认工作区也可改名 |
| DELETE | `/api/workspaces/<id>` | 永久删除；`confirm_name`（体或 query）必须匹配名称，默认工作区 409 |
| GET | `/api/workspaces/<id>/sessions?limit=&offset=` | 会话列表，按 `updated_at desc`，含标题与消息数；标题优先为 `sessions.title`，缺失时回退首条用户消息 |
| GET | `/api/workspaces/<id>/files?path=` | 目录列表 `{entries, truncated, usage}`，目录在前、最多 500 项 |
| POST | `/api/workspaces/<id>/files?path=` | multipart `files` 上传一个或多个文件到 `path` 目录 |
| GET | `/api/workspaces/<id>/files/content?path=` | 下载文件，`Content-Disposition: attachment` + `nosniff` |
| DELETE | `/api/workspaces/<id>/files?path=&recursive=` | 删除文件/目录；非空目录需 `recursive=true`，不允许删除工作区根 |

错误码（统一 `{"detail": {"code", "message"}}`）：`workspace_not_found`（404）、
`workspace_name_conflict`（400）、`workspace_name_invalid`（400）、`workspace_mismatch`（400）、
`default_workspace_undeletable`（409）、`workspace_confirm_mismatch`（400）、
`workspace_quota_exceeded`（413）、`workspace_path_invalid`（400）。

- 会话列表与元数据标题优先取 `sessions.title`（AI 生成或手动改名），为空时回退首条 user 消息的
  空白归一化截断，无消息时为“新会话”；会话按 `(workspace_id, updated_at)` 排序，标题不参与排序。
  移动会话不改变标题；自动生成使用 `WHERE title IS NULL` 条件写入，不覆盖已有/手动标题。
- 上传在流式落盘后于工作区行锁内做配额检查；超限删除临时文件并返回可读错误。
- 删除非默认工作区是永久的：级联会话/消息/运行/事件/checkpoint/审批/摘要与 LangGraph thread，
  DB 提交后删除工作区目录；目录删除失败只留下清理脚本可回收的孤儿。

### LangGraph 运行时与新增能力

- 运行时：`framework/agent.py` 使用 LangGraph `StateGraph`（`prepare_context -> model -> execute_tools`），
  session 映射到 `langgraph_thread_id`，状态由 Postgres checkpointer 持久化；编排使用子图。
- 审批：写/破坏性工具通过 `interrupt()` 暂停，聊天返回 `status=requires_approval`，
  `POST .../approvals/<id>` 用 `Command(resume=...)` 恢复；超时默认 600s，
  超时后按拒绝恢复图并继续（令牌加密保存，决策/超时后清除）。
- Checkpoint：成功 run 自动创建，支持手动创建与回退；回退截断后续消息/事件，
  并从目标 LangGraph checkpoint 复制完整图状态到新 thread 继续。
- Memory：用户级 LangGraph Store，成功 run 后后台提炼，`/api/memories` 管理，注入受 token 预算限制。
- 会话标题：首轮成功运行后（初始完成或审批完成路径）使用当前生效模型，根据首条用户消息与助手回复
  生成短标题，默认 ≤30 字符；仅当标题为空且 user 消息恰好一条时尝试一次，失败/超时只记日志并保留首条
  消息回退，不阻塞或改变聊天响应。标题持久化在 `sessions.title`，可经
  `PATCH /api/agents/<name>/chat/<sid>/title` 手动改名（trim 后 1..80 字符，非法 400）。
- 上下文压缩：模型 `context_window` 预算 + 旧工具结果清理 + 结构化累计摘要；在下一次模型调用前按阈值
  自动执行，无需用户操作。`GET .../context` 继续返回占用、阈值与 active 摘要；系统不提供手动压缩接口或按钮。
- 上下文窗口优先取供应商 `/models` 的 `context_window`（兼容 `context_length` 等扩展字段），其次已知模型/供应商预设，最后保守默认值；设置页不再要求手填，只读展示自动值。

## 9. 运维与部署

- `kb-worker` 是独立 compose 服务（同 Agent Runtime 镜像，入口 `python -m agent_runtime.kb_worker`），不暴露端口；
  平台启动不依赖它，worker 挂掉时任务停留在 queued，恢复后继续领取。
- worker 启动时及每轮会回收超过 `AGENT_KB_JOB_STALE_SECONDS` 的 running 任务，标记失败并清理切块。
- 运维命令：`docker compose build agent-runtime kb-worker && docker compose up -d kb-worker`，
  日志看 `docker compose logs -f kb-worker`。

### 9.1 Docker Compose（推荐）

```bash
cd deploy
cp .env.example .env        # 至少填 JWT_SECRET；DEEPSEEK_API_KEY 可留空
docker compose up -d --build
docker compose ps           # 等 db/hub-server/tool-bridge/sandbox/agent-runtime 变 healthy
```

- 迁移由一次性服务 `migrate-hub-server` / `migrate-agent-runtime` 自动执行。
- `sandbox` 服务挂载 `/var/run/docker.sock`（高权限，只应在受信任宿主机部署），
  不发布宿主机端口；`agent-runtime` 通过 `http://sandbox:8000` 调用它，自身不挂 socket。
- 工作区工具默认关闭；关闭时 sandbox 不创建工作区容器，开启后按 `(user_id, workspace_id)`
  懒创建并复用。升级时先部署 sandbox，再部署 agent-runtime。
- 只改 agent 代码时：

```bash
cd deploy
docker compose build agent-runtime
docker compose up -d agent-runtime
docker compose logs -f agent-runtime
```

- 重启后保留数据：`db-data`（数据库）与 `agent-runtime-workspaces`（工作区）都是命名卷。
- 受限网络（代理/自签名 CA/私有 npm 源）构建 gateway 时，给 `docker build` 传
  `NODE_USE_ENV_PROXY=1`、`PROXY_CA_CERT_B64`、`NPM_REGISTRY`；普通环境不用。
  具体命令见根 README「Docker Compose 部署」。

### 9.2 本地开发

```bash
# 依赖与数据库
uv sync
cd web-console && npm install && cd ..
cd deploy && docker compose up -d db && cd ..

# 迁移（Hub Server + Agent Runtime）
uv run alembic -c hub-server/hub_server/alembic.ini upgrade head
uv run alembic -c agent-runtime/agent_runtime/alembic.ini upgrade head

# agent 服务
set -a; source .env.local; set +a
uv run uvicorn agent_runtime.app:app --host 0.0.0.0 --port 8003 --workers 2 --access-log
```

### 9.3 迁移、清理与排障

```bash
# 迁移
uv run alembic -c agent-runtime/agent_runtime/alembic.ini upgrade head
uv run alembic -c agent-runtime/agent_runtime/alembic.ini heads

# 按保留天数清理过期数据与工作区孤儿；加 --dry-run 只报告不修改
AGENT_RUNTIME_DATABASE_URL='postgresql+asyncpg://agent_hub:agent_hub_dev@127.0.0.1:5432/agent_runtime' \
AGENT_RETENTION_DAYS=30 \
uv run python scripts/cleanup_agent_data.py --dry-run

# 健康检查（容器内）
docker compose exec -T agent-runtime python -c \
  "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/health').read())"
```

- 清理规则：**不删除仍存在于 `workspaces` 表中的工作区目录**（无论 mtime 多旧）；
  只删除已不存在工作区且超过保留期的孤儿目录 `<root>/<user>/workspaces/<id>`，以及超过
  保留期且数据库会话已不存在的旧按会话目录。数据库过期运行/事件/FileStore 文件仍由
  `purge_older_than` 处理。旧按会话目录不迁移，需要保留/立即清理时由运维手动处理。
- `GET /api/agents` 需要 Bearer 令牌；登录后可用于确认注册表与工具发现是否正常。
- 多 worker：运行互斥与事件顺序由数据库保证；FileStore 默认使用数据库实现。
- 超过 15 分钟的 `running` 运行会在下次 `RunStore.start` 时自动置为 `error`，
  避免进程崩溃后会话永久 409。
- 工作区工具默认关闭；启用时走 `sandbox` 工作区容器（无网络、只读根、非 root、仅挂当前
  工作区目录）。sandbox 挂载 Docker socket，属于高权限服务，启用前请完成隔离与安全验证。

## 10. 性能观测（本机实测）

> 以下数值是 LangGraph 迁移前的基线；迁移后新增 checkpointer、审批与压缩节点，
> 启动时间、镜像体积与推理链路的耗时需以最新压测为准。

| 指标 | 实测值 | 说明 |
|---|---|---|
| agent 镜像大小 | ~923 MB | litellm / fastmcp / tokenizers 等依赖 |
| `import agent_runtime.app` | ~0.7 s | litellm 惰性导入，不在启动路径 |
| 首次 `import litellm` | ~1.9 s | 第一次真实模型调用时发生 |
| 工具发现缓存 | 60 s | `AGENT_TOOL_CACHE_TTL`；按Tool Bridge origin 缓存 |
| 长任务超时 | 300 s | 与 nginx `proxy_read_timeout` 对齐；单次编排最多 32 次模型调用，长任务需关注 |

结论：健康检查 `start_period: 10s` 仍足够；镜像体积主要来自模型/ MCP 依赖，
若需瘦身可改用 `fastmcp-slim[client]` 或把模型网关拆成独立服务（后续优化）。
