# Proposal

## Why

当前 `frontend/Dockerfile` 是多阶段构建：既用 Node 构建前端，又用 nginx 托管静态资源并承担整套应用的 `/api` 反向代理、超时和请求体限制。后端路由和网关策略因此写在 `frontend/` 目录里，前端与基础设施职责耦合：改网关要重建前端镜像，部署和排障时也很难判断问题属于前端还是网关。

## What Changes

- 新增顶层 `gateway/` 服务，拥有自己的 Dockerfile、nginx 配置和启动检查脚本：
  - `gateway/Dockerfile`：多阶段构建（Node 构建 `frontend/` → nginx 运行）。
  - `gateway/nginx/default.conf.template`：静态资源、SPA fallback、`/api` 路由、超时与请求体限制。
  - `gateway/nginx/10-check-upstream-env.sh`：上游环境变量检查。
- `frontend/` 只保留源码、Vite 配置和开发代理：移除 `frontend/Dockerfile`、`frontend/nginx/`、`frontend/.dockerignore`。
- `deploy/docker-compose.yml` 将 `web` 服务替换为 `gateway` 服务：构建上下文为仓库根，Dockerfile 为 `gateway/Dockerfile`，端口仍为 8080，环境变量仍是 `UPSTREAM_SERVER` / `UPSTREAM_AGENT`。
- 网关行为保持不变：`/api/auth/*`、`/api/admin/*`、`/api/model-config/{options,providers}` → server；其余 `/api` → agent；静态资源和 SPA fallback 不变；请求体 25m、代理超时 300s、`10-check-upstream-env.sh` 检查不变。
- 更新 README、frontend README、部署命令和本地开发说明；Vite 的 dev proxy 保留为纯开发用途，并注明与 gateway 路由需保持一致。
- **BREAKING**：Compose 服务名从 `web` 改为 `gateway`，依赖 `docker compose logs web`、`docker compose build web` 或旧镜像名的脚本/文档需要同步修改。

不改应用 API、前端页面行为、数据库或测试；这是一次基础设施/所有权重构。

## Capabilities

### New Capabilities

（无。纯基础设施重构，没有 spec 级行为变化；已在 `.openspec.yaml` 设置 `skip_specs: true`。）

### Modified Capabilities

（无。）

## Impact

- 代码/目录：新增 `gateway/`；删除 `frontend/Dockerfile`、`frontend/nginx/`、`frontend/.dockerignore`；新增根 `.dockerignore` 控制构建上下文。
- 部署：`deploy/docker-compose.yml` 的 `web` → `gateway`；镜像名 `agent-hub-gateway`；端口 8080 和上游环境变量不变。
- 文档：README、`frontend/README.md`、`frontend/vite.config.js` 注释、部署/排障命令。
- 测试：无新增单元测试；通过 `docker compose config`、gateway 镜像构建、nginx 配置检查、静态/SPA/auth/API 冒烟和全量测试验证行为不变。
- 兼容性：应用 HTTP 接口、路由规则、超时和请求体限制不变；只有 Compose 服务名/镜像名变化。
- 数据：无数据库变更，无数据迁移。
