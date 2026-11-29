# Design

## Context

当前部署形态：

```
web-console/
├── Dockerfile          # builder: node + npm ci + vite build；runtime: nginx
├── .dockerignore
└── nginx/
    ├── default.conf.template   # 静态/SPA + /api 路由 + 超时/请求体
    └── 10-check-upstream-env.sh
deploy/docker-compose.yml: 原前端服务 build.context = ../web-console
```

`web-console/Dockerfile` 同时拥有 npm 构建、静态托管和 API 网关职责；compose 的原前端服务是整套应用的唯一入口。Vite 的 dev proxy 在 `web-console/vite.config.js` 中，仅用于本地开发。动机见 `proposal.md`。

## Goals / Non-Goals

**Goals:**

- 把 nginx/网关从 `web-console/` 移出，建立顶层 `gateway/` 服务与清晰的职责边界。
- 保持应用的 HTTP 路由、静态资源、SPA fallback、超时和请求体限制完全不变。
- 保持镜像构建的层缓存（npm ci）和受限网络构建参数。
- 更新 compose、文档和本地开发说明，使 gateway 成为唯一入口。

**Non-Goals:**

- 不更换 nginx（不引入 Caddy/Traefik）。
- 不改变应用 API、鉴权、前端页面或数据库。
- 不把 Vite dev server 纳入 gateway；本地开发仍用 Vite。
- 不新增多级网关、服务网格或 TLS 终止。

## Decisions

### 1. 独立 `gateway/` 服务，而不是只移动配置文件

新目录：

```
gateway/
├── Dockerfile
├── nginx/
│   ├── default.conf.template
│   └── 10-check-upstream-env.sh
└── README.md（可选，说明路由）
web-console/            # 只保留源码、vite.config.js、package*.json
```

- `gateway/Dockerfile` 多阶段：Node 构建 `web-console/` 的 `dist` → nginx runtime。
- gateway 镜像只负责静态/SPA 和 `/api` 反代；web-console 不再有 Dockerfile/nginx。
- **替代方案**：只把 `web-console/nginx` 移到 `deploy/nginx/`，仍由 web-console 镜像运行 nginx。放弃，因为职责仍然耦合，只是路径变了。

### 2. 构建上下文改为仓库根，新增根 `.dockerignore`

- Compose `gateway.build.context: ..`，`dockerfile: gateway/Dockerfile`。
- gateway Dockerfile：

```dockerfile
FROM node:24-alpine AS builder
WORKDIR /build
COPY web-console/package.json web-console/package-lock.json ./
# 保留 NPM_REGISTRY / NODE_USE_ENV_PROXY / PROXY_CA_CERT_B64 构建参数
RUN npm ci
COPY web-console/ ./
RUN npm run build

FROM nginx:1.27-alpine
COPY gateway/nginx/default.conf.template /etc/nginx/templates/default.conf.template
COPY gateway/nginx/10-check-upstream-env.sh /docker-entrypoint.d/10-check-upstream-env.sh
COPY --from=builder /build/dist /usr/share/nginx/html
```

- 新增根 `.dockerignore`，排除 `.git`、`.venv`、`node_modules`、`web-console/dist`、测试缓存等；否则根上下文会把整个仓库发送给 Docker daemon。
- **替代方案**：保留 `web-console/.dockerignore` 和 web-console 构建上下文。放弃，因为 gateway 需要同时访问 `web-console/` 和 `gateway/`。

### 3. Compose 服务改名：新增 `gateway` 替代原前端服务

```yaml
gateway:
  image: agent-hub-gateway:local
  build:
    context: ..
    dockerfile: gateway/Dockerfile
  environment:
    UPSTREAM_HUB_SERVER: http://hub-server:8000
    UPSTREAM_AGENT_RUNTIME: http://agent-runtime:8000
  ports: ["8080:80"]
  depends_on:
    server: { condition: service_healthy }
    agent: { condition: service_healthy }
```

- 端口、环境变量、上游依赖不变。
- **BREAKING**：服务名和镜像名变化，依赖旧服务名的 `docker compose logs`、`docker compose build` 命令需更新；文档给出迁移说明。
- 如果希望减少破坏，可以保留原服务名只换 Dockerfile；但用户明确希望 gateway 语义，采用 `gateway`。

### 4. 路由/超时/请求体全部由 gateway 拥有，行为不变

- nginx 配置内容从 `web-console/nginx/default.conf.template` 原样迁移，只更新注释中的路径：
  - `/api/auth`、`/api/admin`、`/api/model-config/{options,providers}` → `UPSTREAM_HUB_SERVER`
  - 其余 `/api` → `UPSTREAM_AGENT_RUNTIME`
  - 静态资源长缓存、`index.html` 不缓存、SPA fallback
  - `client_max_body_size 25m`、`proxy_send_timeout/read_timeout 300s`
  - `10-check-upstream-env.sh` 仍检查两个上游变量
- `web-console/vite.config.js` 的 dev proxy 保留；注释注明它只服务本地开发，部署路由以 `gateway/nginx/default.conf.template` 为准。

### 5. 镜像命名与文档

- gateway 镜像名：`agent-hub-gateway:local`（compose `image`）。
- README 的架构图、服务表、Docker Compose 命令、构建参数、排障命令改为 `gateway`。
- `web-console/README.md` 删除 Docker/nginx 内容，只保留本地开发、构建和 Vite proxy 说明。
- `web-console/vite.config.js` 注释更新。
- 部署文档说明 gateway 是唯一入口，web-console 不再单独产出镜像。

## Risks / Trade-offs

- [服务名/镜像名变化破坏旧命令] → 在 proposal 标记 BREAKING，README 提供迁移命令；保留一次 release 的说明。
- [根构建上下文变大] → 根 `.dockerignore` 排除 `.git`、`.venv`、`node_modules`、`dist`、缓存；构建前验证上下文大小/缓存命中。
- [Vite dev proxy 与 gateway 路由漂移] → 在 `vite.config.js` 注释和 web-console README 中声明 gateway 是部署路由的唯一来源；后续可用脚本对比路径规则。
- [web-console Dockerfile 删除影响 CI/脚本] → 全仓库搜索 `web-console/Dockerfile`、旧 `build` 命令、`deploy-web` 并更新；CI 改为 build gateway。
- [nginx 配置迁移出错] → 迁移后 `nginx -t`/容器启动加 `docker compose config`；冒烟覆盖 auth、admin、model-config、agent API、静态与 SPA。
- [gateway 与 web-console 版本耦合] → gateway 镜像仍包含 web-console 构建阶段，前端改动仍需重建 gateway；这是静态托管的必然耦合，但职责和目录已分离。

## Migration Plan

1. 创建 `gateway/` 目录、Dockerfile、nginx 配置和启动检查脚本；把 `web-console/nginx/*` 内容迁移过去。
2. 新增根 `.dockerignore`；删除 `web-console/Dockerfile`、`web-console/nginx/`、`web-console/.dockerignore`。
3. 修改 compose：服务名改为 `gateway`，build context `..`，dockerfile `gateway/Dockerfile`，image `agent-hub-gateway:local`。
4. 更新 README、web-console README、Vite 注释、部署/排障命令。
5. 验证：
   - `docker compose config`
   - `docker compose build gateway`
   - `docker compose up -d gateway` 后检查 `docker compose ps`
   - `nginx -t`（镜像内）或启动日志
   - 冒烟：`/`、`/agents`、`/api/auth/login`、`/api/agents`、`/api/knowledge/status`
   - 全量测试（应用代码未变，应保持通过）
6. 回滚：把 compose 恢复为原前端服务指向 `web-console/Dockerfile`，或直接回退本次 commit；无数据库/数据迁移。
