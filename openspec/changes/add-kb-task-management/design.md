# Design

## Context

当前知识库入库是同步的：`knowledge/ingestion.py` 在请求内校验文件、解析、切块、embedding 并写 `kb_chunks`；`kb_documents` 只有 `ingesting/ready/failed`；前端在知识库详情抽屉里列出全部文档，没有任务队列、分页、筛选、进度、重试或取消。文件格式/解析限制见已完成的 `add-kb-multi-format-ingestion`，本变更新增异步任务层，不改解析器和检索链路。动机见 `proposal.md`。

## Goals / Non-Goals

**Goals:**

- 上传后立即返回任务编号，解析/embedding 在独立 worker 中执行。
- 任务可查询、分页、筛选、看进度、取消、重试；前端有任务中心。
- worker/embedding 是可选依赖，不阻塞平台启动；worker 崩溃不会永久卡任务。
- 保留现有同步上传端点、文档列表和检索行为。

**Non-Goals:**

- 自动重试/指数退避、任务优先级、分布式消息队列、SSE/WebSocket。
- 改变文件格式、解析器、切块算法、embedding 模型/维度或检索契约。
- 跨用户任务队列、任务共享、OCR/音视频等未支持格式。
- 对历史同步入库文档回填任务。

## Decisions

### 1. 数据模型：`kb_jobs` + 文档状态扩展

新增表（Alembic，`down_revision` 为知识库迁移 `e5f6a7b8c9d0`）：

```
kb_jobs
  id uuid pk
  kb_id text fk -> knowledge_bases on delete cascade
  document_id text fk -> kb_documents on delete cascade, unique
  status text            -- queued / running / ready / failed / cancelled
  attempts int default 0
  progress_current int default 0
  progress_total int default 0
  error text null
  cancel_requested bool default false
  created_by int null
  created_at timestamptz
  started_at timestamptz null
  finished_at timestamptz null
```

- 索引：`(status, created_at)`（worker 领取/任务列表）、`(kb_id, created_at)`（按库筛选）、`document_id` 唯一。
- `kb_documents.status` 增加 `queued`（已上传待处理）与 `cancelled`；仍是 text，无需改表。
- 一个文档对应一个任务；重试复用同一任务（attempts 增加），不保留每次尝试的历史行。
- **替代方案**：每次重试新建任务行。放弃，任务中心会重复展示同一文档，查询/去重复杂。

### 2. 异步上传与任务创建

新端点（保留同步端点）：

```
POST /api/knowledge/bases/<id>/documents/jobs
  multipart: files[]（1..AGENT_KB_BATCH_MAX_FILES）
  202 { jobs: [job_payload...], skipped: [existing_payload...] }
```

- 请求内只做：扩展名/大小/批量数/批量总大小校验 → checksum 去重 → 创建 `queued` 文档（保存原始 bytes）+ `queued` 任务 → 提交 → 202。**不解析、不 embedding**。
- 批量校验采用 all-or-nothing：任一文件不合法返回 4xx，不创建任何任务；避免半批任务。
- 去重：
  - 已有同 checksum 的文档/任务 → 不新建，返回 `skipped`（含已有 job/document 状态）；用户可在任务中心重试失败任务。
  - 同一请求内重复 checksum → 只建一个。
- 批量上限：`AGENT_KB_BATCH_MAX_FILES`（默认 10）、`AGENT_KB_BATCH_MAX_BYTES`（默认 20MB，给 gateway 25m 留余量）；单文件仍受 20MB 限制。
- 同步端点 `POST .../documents` 行为不变；它不创建 job，属于兼容路径。前端默认改用异步端点。

### 3. 任务处理：复用解析/切块/embedding

把 `ingestion.py` 拆成：

- `create_document(..., status="ingesting"|"queued")`：校验、checksum、建文档（原同步路径）。
- `process_document(doc, settings, provider, progress_cb, cancel_check)`：
  - 删除该文档旧 chunks（重试幂等）；
  - `extract_document` → `chunk_text`；
  - 设置 `progress_total`；
  - 按 `embedding_batch_size` 分批 embedding；每批写完更新 `progress_current` 并 commit；
  - 每批前调用 `cancel_check()`；取消则清理 chunks、文档/任务 cancelled；
  - 成功：文档 `ready`、chunk_count；失败：`_mark_failed` 清理 chunks。
- 同步 `ingest_document` 变成“建文档 + `process_document`（无进度回调）”，现有 API/测试行为不变。
- worker 路径：任务已创建、文档已存；领取后调用 `process_document`，回调写 job 进度，cancel 检查读 `b_jobs.cancel_requested`。
- 解析器异常/限制错误沿用 `knowledge-ingestion` 的 `unsupported_file_type`/`legacy_format`/`no_text`/`parse_failed`/`chunk_limit` 映射；worker 把错误写 job.error。

### 4. Worker 进程与领取语义

新增 `agent-runtime/agent_runtime/kb_worker.py`（模块入口 `python -m agent_runtime.kb_worker`）：

```
create_app()  # 复用 DB/Settings 配置；启动不连接 embedding
loop:
  recover_stale_jobs()
  job = claim_one()         # SELECT ... WHERE status='queued'
                            # ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1
  if not job: sleep(AGENT_KB_WORKER_POLL_SECONDS); continue
  mark running, attempts+=1, started_at
  provider = get_provider(app.config, settings)
  if provider is None: fail job (embedding_not_configured); continue
  process_document(..., progress_cb, cancel_check)
  mark ready/failed/cancelled, finished_at
```

- `FOR UPDATE SKIP LOCKED` 保证多 worker/多容器不重复领取；v1 compose 跑 1 个 worker，可水平扩容。
- 进度：每批 embedding 后更新 `progress_current` 并 commit；任务中心轮询看到。
- 取消：API 设置 `cancel_requested=true`；worker 在批次边界检查并停止，清理 chunks，任务/文档 `cancelled`。运行中 embedding 请求不能被中断，取消延迟最多一个 batch。
- 失败：解析/embedding/未知异常 → job `failed` + 可读 error；文档 `failed`，chunks 清理；worker 进程继续下一次循环，不崩溃。
- stale 恢复：worker 启动/定期把 `running` 且 `started_at` 早于 `AGENT_KB_JOB_STALE_SECONDS`（默认 1800s）的任务置为 `failed`（文档 failed，error=worker 超时），由用户手动 retry；避免双 worker 并发处理未死任务。
- embedding 不可用时 worker 不退出：任务失败并记录原因；用户启动 embedding 后 retry。平台启动不依赖 worker/embedding。
- **替代方案**：在 agent web 进程内用后台线程处理任务。放弃，gunicorn 多 worker/重启会丢任务，也无法独立扩容/隔离故障。

### 5. 任务 API

```
GET  /api/knowledge/jobs?status=&kb_id=&q=&limit=&offset=
GET  /api/knowledge/jobs/<id>
POST /api/knowledge/jobs/<id>/retry
POST /api/knowledge/jobs/<id>/cancel
```

- 列表默认 `limit=20`，最大 100；`offset>=0`；按 `created_at DESC`；返回 `{items, total, limit, offset}`。
- `status` 允许 queued/running/ready/failed/cancelled；`q` 对 filename 做 ILIKE（长度限制）；`kb_id` 必须可读。
- 权限：
  - 列表/详情：用户可读的知识库（自己的私有 + shared active）；管理员全部。
  - 上传/重试/取消：需要知识库写权限（owner 或管理员）；普通用户不能操作他人私有库或共享库。
- `job_payload`：id、kb_id、kb_name、document_id、filename、size、status、progress_current/total、chunk_count、attempts、error、cancel_requested、created_at/started_at/finished_at。
- retry：
  - 只允许 failed/cancelled；job → queued，cancel_requested=false，error=null，progress=0，文档 → queued；旧 chunks 由 worker 开始时清理；attempts 增加。
  - ready/running/queued 返回 409。
- cancel：
  - queued → 立即 cancelled；running → 设置 cancel_requested，worker 在批次边界转 cancelled；ready/failed/cancelled 返回 409（幂等可由前端处理）。
- 文档删除仍走现有 `DELETE /api/knowledge/bases/<id>/documents/<doc_id>`；`kb_jobs.document_id` 级联删除。任务中心删除任务即删除对应文档。

### 6. 前端任务中心

- 路由 `/knowledge/tasks`；知识库页顶部提供“任务管理”入口，导航“知识库”在 `/knowledge/tasks` 下保持 active。
- 页面：
  - 表格列：文件、知识库、状态、进度（current/total）、切块数、尝试次数、错误、创建时间。
  - 筛选：状态、知识库、文件名搜索；分页（每页 20）。
  - 自动刷新：存在 queued/running 任务时每 3s 轮询；页面隐藏时暂停；离开页面清除定时器。
  - 操作：失败/取消任务重试；queued/running 取消；支持多选批量重试/取消；跳转到知识库详情（`/knowledge?kb=<id>`）。
- 知识库详情的上传改为多文件异步：
  - `<input multiple>`；调用 `POST .../documents/jobs`；成功后提示“已创建 N 个任务”，提供“查看任务”链接；不再等待解析完成。
  - 保留单文件同步/异步兼容？前端统一走异步；同步端点仅 API 兼容。
- API 封装新增 `api/knowledge.js` 的 upload jobs/list/retry/cancel；任务页组件独立，复用现有样式的表格/弹层。
- 任务中心只展示异步任务；旧同步上传的文档仍在知识库详情文档列表中，不迁移为任务。

### 7. 部署与非阻塞启动

compose 新增 worker（与 agent 同镜像）：

```
kb-worker:
  image: agent-hub-agent:local
  build: same context/dockerfile as agent
  command: ["python", "-m", "agent.kb_worker"]
  environment: 与 agent 相同（DB/embedding/AGENT_KB_*）
  depends_on: db healthy, migrate-agent completed
  restart: unless-stopped
  # 无 ports，不阻塞 gateway/agent
```

- `agent`/`gateway` 不依赖 worker；worker 不健康/未启动时平台照常启动，上传返回 202，任务排队；worker 起来后消费。
- worker 使用 `create_app()` 的 DB/Settings；启动不连接 embedding；任务处理时才构造 provider。
- 新增环境变量：`AGENT_KB_BATCH_MAX_FILES`（10）、`AGENT_KB_BATCH_MAX_BYTES`（20MB）、`AGENT_KB_WORKER_POLL_SECONDS`（2）、`AGENT_KB_JOB_STALE_SECONDS`（1800）。
- gateway 无需新增路由；`/api/knowledge/jobs` 走现有 `/api` → agent。
- 迁移：新 `kb_jobs` 表；`migrate-agent` 执行；现有数据不动。回滚：停 worker/回退镜像，`kb_jobs` 表保留但旧代码忽略；同步端点仍可用。

## Risks / Trade-offs

- [worker 崩溃/重启留下 running 任务] → stale 阈值恢复为 failed，用户 retry；避免双处理。
- [取消运行中任务有延迟] → 只在批次边界检查；前端显示 `cancel_requested`/最终 cancelled，文档说明最多一个 batch。
- [批量上传超过 gateway 25m] → 批量文件数/总字节上限，前端限制并提示；大文件单独上传。
- [任务进度频繁写库] → 每批一次 commit，不逐 chunk 更新；batch 32。
- [worker 与 agent 共享镜像/配置] → compose 环境变量统一，新增 worker 不影响 agent；worker 无端口。
- [去重与重试语义] → checksum 唯一 + 一个文档一个 job；失败/取消重试复用 job，任务中心不重复。
- [旧同步上传与任务中心不一致] → 文档列表保留旧文档；只展示异步任务，文档中明确。
- [多 worker 领取/取消竞态] → `FOR UPDATE SKIP LOCKED` + 状态条件更新；取消检查读 DB。
- [任务/文档无限增长] → 沿用知识库用户数据保留策略，本变更不引入自动清理；后续可单独设计。

## Migration Plan

1. 新增 `kb_jobs` 模型与 Alembic 迁移（`down_revision=e5f6a7b8c9d0`）；更新 `alembic/env.py`。
2. 重构 `ingestion.py` 为 `create_document` + `process_document`，同步路径保持行为。
3. 增加 job service/API、`agent-runtime/agent_runtime/kb_worker.py`、compose `kb-worker`、环境变量。
4. 前端新增任务中心/路由/API，知识库上传改用异步多文件。
5. 验证：迁移、单任务成功/失败/取消/重试、多 worker 不重复、任务分页/筛选/权限、前端构建、远程冒烟。
6. 回滚：停 `kb-worker` 并回退镜像/前端；`kb_jobs` 表可保留，同步上传/检索不受影响；新任务不会被旧代码消费，需在回滚前处理队列或接受遗留。
