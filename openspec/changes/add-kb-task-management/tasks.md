# Tasks

## 1. 数据模型与配置

- [x] 1.1 新增 `KbJob` ORM（`kb_jobs`：status/attempts/progress/error/cancel_requested/时间戳，`document_id` 唯一）与 Alembic 迁移（`down_revision=e5f6a7b8c9d0`），更新 `alembic/env.py`；验证 `alembic upgrade head` / `downgrade -1` 可往返，KB 测试库建表成功
- [x] 1.2 增加配置与 `AGENT_KB_BATCH_MAX_FILES` / `AGENT_KB_BATCH_MAX_BYTES` / `AGENT_KB_WORKER_POLL_SECONDS` / `AGENT_KB_JOB_STALE_SECONDS` 环境变量，同步 `.env.example` 与 compose；验证 `Settings.from_env()` 读取覆盖值、非法值 fail fast

## 2. 入库服务重构

- [x] 2.1 把 `ingestion.py` 拆成 `create_document`（校验/checksum/建文档）与 `process_document`（extract/chunk/embedding/进度/取消/失败清理）；同步 `ingest_document` 保持现有行为；验证现有 KB API/解析测试全部通过
- [x] 2.2 新增 job service：创建 queued 任务、按 checksum 去重、按 KB 读/写权限查询、retry/cancel 状态机、stale 任务处理；验证单元/集成测试覆盖合法与非法状态转换
- [x] 2.3 任务处理复用多格式解析与切块限制，确保失败任务不留下部分 `kb_chunks`；验证失败/取消/重试后 DB 状态与切块数量正确

## 3. 任务 API

- [x] 3.1 新增 `POST /api/knowledge/bases/<id>/documents/jobs`：支持多文件、批量数与总字节限制、all-or-nothing 校验、checksum 去重、返回 202 job/document；验证单文件、多文件、非法/超大/重复内容测试
- [x] 3.2 新增 `GET /api/knowledge/jobs` / `GET /api/knowledge/jobs/<id>`：状态/知识库/文件名筛选、limit/offset 分页、总数、时间倒序；验证分页边界、筛选、用户隔离、管理员可见性
- [x] 3.3 新增 `POST /api/knowledge/jobs/<id>/retry` / `cancel`：失败/取消重试、queued/running 取消、非法状态 409、幂等；验证状态机与权限测试

## 4. Worker

- [x] 4.1 新增 `agent-runtime/agent_runtime/kb_worker.py`：`create_app()` + 循环、`FOR UPDATE SKIP LOCKED` 领取、running/attempts、进度回调、取消检查、失败/取消落地、stale running 恢复；验证单 worker 处理、双 worker 不重复、取消、embedding 不可用、stale 恢复测试
- [x] 4.2 compose 新增 `kb-worker` 服务（同 agent 镜像/build、无端口、依赖 db/migrate-agent、共享 env）；验证 `docker compose config`、`docker compose build kb-worker`、worker 启动日志与空闲行为，确认 agent/gateway 不依赖 worker

## 5. 前端任务中心

- [x] 5.1 `api/knowledge.js` 增加异步上传/任务列表/重试/取消；知识库详情上传改为多文件异步并提示任务数量；验证 `docker compose build web` 或 `vite build` 通过
- [x] 5.2 新增 `/knowledge/tasks` 任务中心：状态/知识库/文件名筛选、分页、进度/错误/尝试次数、3s 轮询（页面隐藏暂停）、单条/批量重试/取消、跳转知识库；验证构建与浏览器/远程冒烟

## 6. 文档、部署与集成验证

- [x] 6.1 更新 README 与 `docs/agent-framework.md`：任务 API、worker、compose、环境变量、异步/同步兼容、批量/取消/重试边界；验证文档命令与配置一致
- [x] 6.2 运行全量测试（现有测试 + 新 job/worker/API/前端相关后端用例），验证全部通过；从 GitHub 干净克隆后重跑，验证仓库自包含
- [x] 6.3 远程部署 agent/gateway/kb-worker/web，验证异步多文件上传 → 任务 queued/running/ready、进度显示、失败重试、运行中取消；验证任务分页/筛选和知识库检索不受影响
- [x] 6.4 验证回滚：停止 worker/回退镜像与前端后，同步上传、旧文档和检索仍可用；确认 `kb_jobs` 遗留任务不会被旧代码误消费

## Workflow follow-up

- 评审通过后按项目流程归档本 change，并同步 `knowledge-task-management` 主 spec。
