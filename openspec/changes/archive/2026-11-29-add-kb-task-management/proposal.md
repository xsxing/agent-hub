# Proposal

## Why

知识库入库目前是同步的：上传请求里完成解析、切块和 embedding，请求最长可占用一个 gunicorn worker 数分钟；知识库页只在抽屉里列出文档，没有任务列表、筛选、分页、进度、重试或取消。文档/任务一多，页面难管理，批量上传和大 PDF 也会互相阻塞。

## What Changes

- 新增异步入库任务：
  - 新表 `kb_jobs`（任务生命周期、进度、尝试次数、错误、取消标记）。
  - 上传异步端点 `POST /api/knowledge/bases/<id>/documents/jobs`：接收一个或多个文件，立即返回 202 + `job_ids`；文件先落库为 `queued` 文档，后台处理。
  - 独立 `kb-worker` 服务（同一 agent 镜像，`python -m agent_runtime.kb_worker`）轮询任务；使用 `FOR UPDATE SKIP LOCKED` 原子领取，支持多 worker 扩展。
  - 任务状态：`queued` → `running` → `ready` / `failed` / `cancelled`；记录切块进度、尝试次数、错误、时间戳。
  - 失败/取消任务可手动重试；排队/运行任务可取消；运行中按 embedding 批次检查取消标记并清理部分切块。
- 新增任务管理 API：
  - `GET /api/knowledge/jobs?status=&kb_id=&q=&limit=&offset=`：跨知识库/单库分页查询，按创建时间倒序。
  - `GET /api/knowledge/jobs/<id>`：任务详情。
  - `POST /api/knowledge/jobs/<id>/retry`：失败/取消任务重新入队。
  - `POST /api/knowledge/jobs/<id>/cancel`：取消排队/运行任务。
- 前端知识库页新增“任务”入口/页面（`/knowledge/tasks`），支持：
  - 多文件选择上传，立即创建任务，不阻塞页面；
  - 任务表格（文件、知识库、状态、进度、切块数、尝试次数、错误、时间）；
  - 状态/知识库筛选、文件名搜索、分页；
  - 运行中自动刷新（轮询）、手动刷新；
  - 单条/批量重试、取消；跳转到对应文档/知识库。
- 现有同步上传端点 `POST /api/knowledge/bases/<id>/documents` 保留兼容，文档列表/状态字段保持可用；前端默认改用异步任务端点。
- 新增 `kb_documents.status` 取值 `queued` / `cancelled`，`kb_jobs` 通过 Alembic 迁移；现有文档/知识库数据不迁移、不删除。
- 平台启动不依赖 worker 或 embedding：worker 是独立 compose 服务；未启动/embedding 不可达时任务保持/失败并记录原因，agent、gateway、前端照常启动。
- 新增任务中心文档、环境变量、compose worker 服务与测试。

**不做**：自动重试策略/指数退避（v1 只做手动重试）、任务优先级、分布式消息队列、SSE/WebSocket 推送（用轮询）、OCR/音视频等仍未支持的格式、跨用户共享任务队列。

## Capabilities

### New Capabilities

- `knowledge-task-management`: 异步入库任务的生命周期、worker 执行语义、任务查询/分页/权限、取消/重试，以及前端任务中心与多文件上传契约。

### Modified Capabilities

（无。现有 `knowledge-ingestion` 的文件格式/解析/同步入库行为不变；本变更新增异步任务层。）

## Impact

- 数据：新增 `kb_jobs` 表/Alembic 迁移；`kb_documents.status` 增加 `queued`/`cancelled` 取值；现有数据保留。
- 代码：`agent-runtime/agent_runtime/knowledge/` 新增 job 模型/服务/worker；`ingestion.py` 拆出“建文档 + 处理文档”；`api.py` 增加 jobs 端点；`agent-runtime/agent_runtime/kb_worker.py` 入口。
- 部署：`deploy/docker-compose.yml` 新增 `kb-worker` 服务（同 agent 镜像、无端口、依赖 db/migrate-agent），新增 `AGENT_KB_JOB_*` 配置；gateway 无需新增路由（jobs 走现有 `/api`）。
- 前端：`KnowledgeView.vue` 增加任务入口/多文件上传；新增任务中心页面/组件与 API 封装。
- 测试：新增 job 生命周期、worker 领取/取消/重试、API 分页/权限、前端构建与远程端到端测试；现有全量测试保持通过。
- 兼容性：同步上传端点保留；新增端点与任务中心不改变现有 agent/检索行为。
- 运维：worker 异常/重启后的任务恢复、stale running 处理需要明确；worker 与 agent 共享镜像和 DB 连接配置。
