# Tasks

## 1. Gateway 目录与镜像

- [x] 1.1 新建 `gateway/`、`gateway/nginx/`，把 `frontend/nginx/default.conf.template` 与 `10-check-upstream-env.sh` 迁入并更新注释路径；验证文件存在、内容与当前路由一致
- [x] 1.2 新建 `gateway/Dockerfile`（Node 构建 `frontend/` → nginx runtime），保留 `NPM_REGISTRY` / `NODE_USE_ENV_PROXY` / `PROXY_CA_CERT_B64` 构建参数；验证 `docker compose build gateway` 或 `docker build -f gateway/Dockerfile .` 成功
- [x] 1.3 新增根 `.dockerignore`（排除 `.git`、`.venv`、`node_modules`、`frontend/dist`、缓存）；验证构建上下文不包含这些目录且 npm 层缓存仍命中
- [x] 1.4 删除 `frontend/Dockerfile`、`frontend/nginx/`、`frontend/.dockerignore`；验证 `grep -R "frontend/nginx\|frontend/Dockerfile"` 无残留引用，`frontend` 仍可 `npm run build`

## 2. Compose 与网关启动

- [x] 2.1 在 `deploy/docker-compose.yml` 把 `web` 改为 `gateway`：`image: agent-hub-gateway:local`、`build.context: ..`、`dockerfile: gateway/Dockerfile`、端口 8080、`UPSTREAM_SERVER/AGENT`、依赖 server/agent；验证 `docker compose config`
- [x] 2.2 启动 gateway 并检查容器 healthy/运行；验证 `docker compose logs gateway` 无上游/nginx 配置错误
- [x] 2.3 冒烟网关路由：`/`、`/agents`（SPA fallback）、`/api/auth/login`、`/api/agents`、`/api/knowledge/status`；验证响应与改造前一致

## 3. 文档与开发说明

- [x] 3.1 更新 README 的架构图、服务表、Docker Compose 命令、镜像名、排障命令（`web` → `gateway`）；验证文档中的命令可执行
- [x] 3.2 更新 `frontend/README.md` 与 `frontend/vite.config.js` 注释：frontend 只负责源码/本地 Vite，部署路由以 gateway 为准；验证不再出现 frontend 自带 nginx/Dockerfile 的说明

## 4. 集成验证与回滚

- [x] 4.1 运行全量测试（应用代码未变，应保持通过）；验证无回归
- [x] 4.2 从 GitHub 干净克隆后执行 `docker compose config`、`docker compose build gateway`，验证仓库自包含
- [x] 4.3 远程部署 gateway 并复跑静态/SPA/auth/API/knowledge 冒烟，验证 gateway 成为唯一入口、旧 `web` 命令不再被使用
- [x] 4.4 验证回滚：把 compose 恢复为 `web` + `frontend/Dockerfile`（或回退本次 commit）后服务可启动；验证无数据库/数据迁移依赖

## Workflow follow-up

- 评审通过后按项目流程归档本 change（无 spec 同步）。
