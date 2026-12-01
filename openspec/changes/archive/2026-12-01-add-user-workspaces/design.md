# Design

## Context

- 会话表 `sessions` 目前只有 `user_id` / `kind`，没有任何工作区字段；前端每个页面只在 localStorage 里存一个 `session_id`，没有会话列表接口。
- 工作区是隐藏的：`framework/workspace.py` 的 `Workspace` 固定使用 `<root>/<user_id>/<session_id>`，`WorkspaceToolSource` / `SandboxToolSource` 校验 `ctx.session_id`，sandbox API 接收 `{user_id, session_id}`，容器键与挂载都是 `(user_id, session_id)`。
- 工作区工具默认关闭，由 `AGENT_WORKSPACE_TOOLS_ENABLED` + agent 的 `workspace_tools` 双重控制；关闭时不会创建任何 sandbox 容器。
- `agent-runtime` 用多个 uvicorn worker，`sandbox` 独立进程并通过命名卷共享工作区；只有 `sandbox` 挂 Docker socket。
- 市场产品（ChatGPT Projects / Claude Projects）的隔离边界是项目/工作区：项目内会话共享项目文件与指令，不同项目隔离，会话可在项目间移动，删除项目级联删除项目内会话与项目专属文件。本设计沿用该模型。
- 动机与范围见 `proposal.md`；对外行为见 `specs/`。

## Goals / Non-Goals

**Goals:**

- 工作区成为**文件存储与 sandbox 隔离**的边界；同一工作区的会话共享文件，不同工作区/用户互不可见。
- 会话强制归属工作区，每用户一个不可删除的默认工作区；旧会话回填默认工作区（对话历史保留），旧目录不迁移、不再读取。
- 提供工作区 CRUD、文件管理与会话归属 API，以及聊天/简历/agents 的工作区侧栏与文件浏览器。
- 删除遵循市场语义：永久级联、输入名称确认、默认工作区不可删、删除前可移动会话。

**Non-Goals:**

- 不做团队/共享工作区、成员角色与跨用户协作（工作区仍为个人所有）。
- 不保留旧按会话工作区路径、旧 sandbox 会话作用域或旧文件迁移兼容；旧目录不迁移、不再读取。
- 不做归档、回收站或软删除恢复窗口；本变更的删除是永久的（市场产品的 Archive 留作后续能力）。
- 不把知识库/技能绑定提升到工作区级；它们继续按会话绑定。
- 不做在线富文本编辑、文件版本历史或工作区文件向量化。
- 不提供单个会话的删除/重命名（会话可移动，删除通过删除工作区完成）；管理员不获得浏览他人私有工作区的后门。
- 不做配额分级/套餐限制与工作区模板。

## Decisions

### D1 工作区是存储与隔离单元，会话是对话单位

文件路径：

```
<workspace_root>/<user_id>/workspaces/<workspace_id>/
```

`Workspace` MUST 携带 `workspace_id`，路径固定为 `workspaces/<workspace_id>`；不保留旧会话路径。同一工作区的全部会话解析到同一目录；`ctx.workspace_id` 必须与绑定工作区一致，`ctx.user_id` 必须与目录所有者一致。

- 理由：只有把存储与 sandbox 挂载提升到工作区，文件才能真正跨会话共享；仅做页面汇总或复制同步会产生两份真相与冲突。
- 备选：每会话各存、工作区页面聚合 → 无法共享；工作区目录做 symlink 聚合 → 路径逃逸与容器挂载复杂；复制/同步 → 冲突与配额不准确。均放弃。

### D2 强制归属 + 默认工作区

新增表：

```sql
workspaces(
  id          TEXT PRIMARY KEY,          -- uuid4
  user_id     INTEGER NOT NULL,
  name        TEXT NOT NULL,
  is_default  BOOLEAN NOT NULL DEFAULT false,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (user_id, name)
);
CREATE UNIQUE INDEX uq_workspaces_default_per_user
  ON workspaces (user_id) WHERE is_default;
```

`sessions` 增加 `workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE`，并加索引；同时增加 `updated_at TIMESTAMPTZ NOT NULL DEFAULT now()`，由消息写入时刷新，供会话列表排序。

- 默认工作区：每用户恰好一个，名称优先 `默认工作区`（重名时加数字后缀），由 `ensure_default_workspace(user_id)` 懒创建；用部分唯一索引 + `ON CONFLICT DO NOTHING` 解决多 worker 并发。
- 默认工作区可重命名，但不可删除；`is_default` 才是身份，名称不是。
- 新用户第一次列工作区或第一次聊天时创建默认工作区；已有会话的用户在迁移中创建。
- 备选：`workspace_id` 可空（用户已否决）；每个旧会话自动建一个工作区（工作区列表会被历史会话淹没，且不满足“每个会话都属于工作区”的产品语义）。放弃。

### D3 会话绑定、移动与列表

- `POST /api/agents/{name}/chat` 的请求体增加可选 `workspace_id`：
  - 新会话：使用指定工作区（校验所有权），缺省用默认工作区；
  - 已有 `session_id`：必须是同一工作区，否则 400 `workspace_mismatch`；忽略前端传入的其他值。
- 新增会话元数据 `GET /api/agents/{name}/chat/{session_id}` → `{session_id, agent, workspace_id, title, created_at, updated_at}`，用于前端按会话定位工作区（不读取旧 localStorage 兼容键）。
- 新增移动 `PATCH /api/agents/{name}/chat/{session_id}/workspace`，体 `{workspace_id}`：目标必须是自己的工作区；成功后会话从原工作区消失、出现在目标工作区。
- 新增 `GET /api/workspaces/{id}/sessions?limit=&offset=`：按 `updated_at desc` 返回 `{session_id, agent, title, created_at, updated_at, message_count}`；`title` 取首条 user 消息截断（约 80 字符），没有消息时为“新会话”。
- 会话列表按 `(workspace_id, updated_at)` 建索引；标题用 lateral join 取首条消息，避免给 `sessions` 增加标题列。

### D4 工作区文件 API

所有接口要求 Bearer 令牌并按所有者隔离（跨用户一律 404）。路径使用工作区相对路径，复用 `_validate_relative` 与 `resolve()` 真实路径校验，绝对路径、`..`、越界符号链接一律拒绝。

| 方法 | 路径 | 行为 |
|---|---|---|
| GET | `/api/workspaces` | 工作区列表，含 `is_default`、会话数、文件/字节用量 |
| POST | `/api/workspaces` | `{name}` 创建；名称在用户内唯一（大小写不敏感） |
| PATCH | `/api/workspaces/{id}` | `{name}` 重命名 |
| DELETE | `/api/workspaces/{id}` | 体或参数 `confirm_name`；默认工作区 409；名称不符 400 |
| GET | `/api/workspaces/{id}/sessions` | 会话列表 |
| GET | `/api/workspaces/{id}/files?path=` | 目录列表（`entries`、`truncated`、`usage`），默认根目录 |
| POST | `/api/workspaces/{id}/files?path=` | multipart 上传一个或多个文件到 `path` 目录 |
| GET | `/api/workspaces/{id}/files/content?path=` | 下载文件；`Content-Disposition: attachment` + `nosniff` |
| DELETE | `/api/workspaces/{id}/files?path=&recursive=` | 删除文件；非空目录必须 `recursive=true` |

- 上传：先校验文件名不含路径分隔符，流式写入临时文件并累计大小；单文件、工作区总字节与文件数超限时删除临时文件并返回可读错误。配额检查与落盘在同一工作区行锁内完成（`SELECT ... FOR UPDATE` 工作区行），避免多 worker 并发超卖。
- 列表：最多返回 500 项并带 `truncated` 标记；目录排在文件前。
- 下载：流式响应，未知类型按 `application/octet-stream`；不内联渲染 HTML。
- 删除目录：先确认递归参数；不允许删除工作区根。
- 文件浏览与工作区工具开关解耦：开关关闭时仍可上传/下载/删除，只是 agent 没有 Terminal/FileEditor/Glob/Grep。

### D5 sandbox 按工作区隔离

- sandbox 请求 MUST 携带 `workspace_id`；容器键固定为 `(user_id, "workspace", workspace_id)`，不保留会话作用域容器。
- 挂载路径固定为 `<volume>/<user_id>/workspaces/<workspace_id>`；labels 增加 `workspace_id`；容器名用工作区 scope 的哈希。
- 同一 `(user_id, workspace_id)` 复用同一容器，因此同工作区会话共享 `/workspace` 挂载；不同工作区使用不同容器与挂载。
- `ToolContext` 增加 `workspace_id`；`SandboxToolSource` 在请求中携带它；`Workspace` 校验 `ctx.workspace_id`。
- 现有资源限制、`--network none`、只读根、非 root、cap-drop、超时/输出截断、空闲回收、LRU 全部不变。
- 部署顺序：先升级 sandbox（要求 `workspace_id`），再升级 agent-runtime（发送它）；不回退到进程内执行。

### D6 删除语义（对齐市场）

- 非默认工作区删除是永久的：删除工作区行（`ON DELETE CASCADE` 带走 sessions 及 messages / runs / events / agent_files / checkpoints / approvals / summaries），删除 LangGraph thread，删除工作区目录。
- 请求必须带 `confirm_name`，与工作区名精确匹配（去首尾空格）；默认工作区返回 409 `default_workspace_undeletable`。
- LangGraph thread：优先使用 saver 的 `adelete_thread`；不可用时按 `thread_id` 删除 `checkpoints` / `checkpoint_blobs` / `checkpoint_writes` 行，失败只记录日志（保留清理会兜底）。
- 文件删除在 DB 提交后执行；失败记录日志并留下可被清理脚本回收的孤儿目录。
- 删除前支持移动会话；UI 展示将删除的会话数与文件数，并要求输入工作区名。
- 备选：软删除/回收站、先强制解绑会话。用户要求对齐市场且会话强制归属，采用“可先移动 + 永久删除 + 强确认”；归档/回收站列为非目标。

### D7 迁移与旧目录下线

Alembic（agent-runtime 库）：

1. 创建 `workspaces`、部分唯一索引与 `(user_id, name)` 唯一约束。
2. `sessions` 增加可空 `workspace_id`、`updated_at`。
3. 按 `DISTINCT sessions.user_id` 插入默认工作区（Python 生成 uuid），回填所有会话；没有会话的用户由运行时懒创建。
4. 将 `workspace_id` 设为 NOT NULL 并加 FK/索引；`updated_at` 回填为 `created_at`。

旧数据：本变更**不迁移**旧按会话目录。

- 升级只做 DB 回填：已有会话 → 默认工作区；不复制、不改写磁盘上的旧目录。
- 新版本不读取旧 `<user_id>/<session_id>/`，也不提供任何兼容路径；旧目录保持原状，运维可手动备份/删除。
- 部署顺序：备份数据库与命名卷 → 停写/维护窗口 → Alembic → 部署新版本 → 验证。

前端：不读取旧 localStorage 会话键；工作区/会话状态只使用 URL query 与 store。聊天 API 不传 `workspace_id` 时仍落到默认工作区（产品默认，不是旧兼容）。

### D8 前端工作区壳层

新增 Pinia `workspace` store：工作区列表、当前选中工作区（localStorage + URL query 同步）、当前工作区的会话列表、加载/错误状态，以及工作区 CRUD、移动会话、文件操作封装。

`WorkspaceSidebar.vue` 放在 `/chat`、`/resume`、`/agents` 的左侧（窄屏可折叠）：

```
┌─────────────────────┬──────────────────────────────────┐
│ [默认工作区 ▾]  +    │  当前会话 / 简历工作台 / agent     │
│ [+ 新建会话]         │                                  │
│ ── 会话 ───────────  │                                  │
│ 分析销售数据   chat  │                                  │
│ 写季度报告     agent │                                  │
│ 整理简历       resume│                                  │
│ ───────────────────  │                                  │
│ [工作区文件] [⋯]     │                                  │
└─────────────────────┴──────────────────────────────────┘
```

- 路由/状态：`?workspace=<id>&session=<id>` 为可分享状态；无 query 时依次回退 localStorage、默认工作区。会话若属于其他工作区，打开时自动切换。
- `ChatView` / `ResumeView` / `AgentView` 复用侧栏；简历页左栏的简历列表保留，简历页变成“工作区侧栏 + 简历列表 + 对话”三栏，窄屏折叠。
- `WorkspaceFilesDrawer.vue`：面包屑、目录列表、上传（多文件）、下载、删除（文件/非空目录二次确认）、配额用量与错误提示。
- `WorkspaceDeleteDialog.vue`：展示“将永久删除 N 个会话、M 个文件”，要求输入工作区名；默认工作区不显示可用删除入口。
- `MoveSessionDialog.vue`：选择目标工作区移动会话。
- “新建会话”只清空当前会话，不立即建库；首次发送时带 `workspace_id`，响应写入侧栏列表。
- 侧栏加载失败时显示错误与重试，主聊天区保留已加载内容；选中的工作区不存在时回退默认工作区。

### D9 权限与错误

- 所有工作区 API 走现有 JWT 透传鉴权；越权/不存在统一 404（不区分），未认证 401。
- 管理员不获得他人私有工作区的隐式访问；这是与订单/简历“管理员可看”策略的有意差异，因为工作区文件属于原始文件内容。
- 错误码：`workspace_not_found`（404）、`workspace_name_conflict`（400）、`workspace_mismatch`（400）、`default_workspace_undeletable`（409）、`workspace_confirm_mismatch`（400）、`workspace_quota_exceeded`（413/400）、`workspace_path_invalid`（400）。

## Risks / Trade-offs

- [删除工作区不可恢复] → 输入名称确认、展示影响面、默认工作区不可删、支持先移动会话；不提供回收站是本变更的明确取舍。
- [旧目录中的历史文件不再可访问] → 明确文档与升级说明；升级前备份命名卷；不提供兼容读取，由运维手动清理。
- [多 worker 配额并发超卖] → 工作区行锁内完成配额检查与落盘；失败清理临时文件。
- [sandbox 只接受 workspace 作用域导致滚动升级不兼容] → 先部署 sandbox，再部署 agent-runtime；不保留旧 session 作用域，升级窗口内旧 agent 的工作区工具会失败而不是回退。
- [大量文件/大文件拖垮列表或内存] → 目录列表上限与 `truncated`、上传流式落盘、下载流式响应、配额前置校验。
- [会话列表标题查询变慢] → `(workspace_id, updated_at)` 索引 + 只取首条 user 消息的 lateral join；后续可加标题列。
- [LangGraph thread 清理失败留下孤儿] → 删除时 best-effort，保留清理脚本兜底；不影响工作区删除结果。
- [强制归属是破坏性 schema 变更] → 维护窗口、备份、Alembic 可 downgrade；旧目录不迁移，回滚后旧目录仍保持原状。
- [管理员无法协助查看用户工作区] → 明确文档为隐私取舍；如需支持，应另做审计授权能力。

## Migration Plan

1. 备份 `agent_runtime` 数据库与工作区命名卷。
2. 停写（维护窗口）；先部署新 sandbox，再执行 Alembic 迁移。
3. 部署新 agent-runtime / 前端；验证默认工作区、旧会话（历史仍在）、会话移动、文件上传下载、删除确认与 sandbox 工具。
4. 旧按会话目录保持原状；确认不再需要后由运维手动备份/删除。
5. 回滚：回滚应用与 Alembic（drop `workspace_id`/`workspaces`）；旧目录未被迁移，回滚后仍按旧路径存在；新工作区目录可保留或由清理脚本回收。

## Open Questions

（无。归档/回收站、协作工作区已明确列为后续能力，不影响本次规格与任务拆分。）
