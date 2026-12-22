# 运维与配置

本文覆盖部署、管理员配置、数据库、环境变量、工作区迁移与清理、可选 embedding 服务，以及已知限制。快速上手命令见仓库根 [`README.md`](../README.md#快速开始)；接口细节见 [`api-reference.md`](api-reference.md)。

## Docker Compose 部署

整套应用（PostgreSQL + 三个后端 + sandbox + gateway + 知识库 worker）用 `deploy/` 下的一条命令起：

```bash
cd deploy
cp .env.example .env      # 至少填好 JWT_SECRET（密钥不入库）；DEEPSEEK_API_KEY 可选，也可启动后在 /settings 配置
docker compose up -d --build
```

然后访问 `http://localhost:8080`（前端，整套应用的唯一入口）。

- 首次启动会自动执行两个库的 Alembic 迁移（`migrate-hub-server` / `migrate-agent-runtime`）。
- `requirements.txt`、Dockerfile 或依赖有变化时必须加 `--build`，否则旧镜像可能缺新包。
- 注册第一个用户（管理员）后，进 `/settings` 配置模型供应商与 API Key，再打开 `/agents` 试用。
- **受限网络构建前端**：gateway 镜像里的 npm 阶段如果需要代理或私有源，可给 gateway 构建传 `NODE_USE_ENV_PROXY=1`、`PROXY_CA_CERT_B64`（自签名代理 CA）与 `NPM_REGISTRY=https://registry.npmjs.org/`；普通环境使用默认 `npm ci` 即可。受限网络可手动构建 gateway 后再启动：

```bash
docker build --network=host \
  --build-arg HTTP_PROXY="$HTTP_PROXY" \
  --build-arg HTTPS_PROXY="$HTTPS_PROXY" \
  --build-arg NO_PROXY="$NO_PROXY" \
  --build-arg NODE_USE_ENV_PROXY=1 \
  --build-arg PROXY_CA_CERT_B64="$PROXY_CA_CERT_B64" \
  --build-arg NPM_REGISTRY=https://registry.npmjs.org/ \
  -t agent-hub-gateway:local -f gateway/Dockerfile .
cd deploy && docker compose up -d --no-build gateway
```

### 服务组成

| 服务 | 说明 | 宿主机端口 |
|---|---|---|
| `db` | PostgreSQL 17，两个库：`hub_server`（Hub Server）、`agent_runtime`（Agent Runtime） | 127.0.0.1:5432 |
| `migrate-hub-server` / `migrate-agent-runtime` | 一次性服务：启动前把两个库分别 Alembic 迁移到 head | — |
| `hub-server` | Hub Server（ASGI/uvicorn）：MCP 服务端（Streamable HTTP/SSE）+ 用户系统 | 不开放 |
| `tool-bridge` | Tool Bridge：调用 MCP 的一方，进程内复用 MCP 会话 | 不开放 |
| `agent-runtime` | Agent Runtime：LangGraph agent 运行时（chat / resume / general / planner / executor / planning） | 不开放 |
| `sandbox` | 工作区沙箱：按 `(user_id, workspace_id)` 创建/复用隔离容器执行工作区工具；唯一挂载 Docker socket 的服务 | 不开放 |
| `kb-worker` | 知识库异步入库 worker（同 Agent Runtime 镜像，`python -m agent_runtime.kb_worker`） | 不开放 |
| `gateway` | 网关：nginx 托管前端静态产物并反向代理 `/api`（含 `/agents` 页面）与 MCP（`/mcp`、`/sse`、`/messages/`） | 8080 |

后端只在 compose 网络内通过服务名互访（容器内都是 8000）；`/api/auth/*`、其余 `/api/admin/*` 与 `/api/model-config/options`、`/api/model-config/providers` 由 gateway/nginx 转给 `hub-server`，`/api/admin/observability/*`、`/api/admin/usage/*`、`/api/admin/quotas/*`、`/api/admin/prompts/*`、`/api/admin/feedback/*` 与其余 `/api` 转给 `agent-runtime`。`/api/model-config/current`（含明文 Key）只在内部链路使用，不从浏览器入口暴露；`/metrics` 只在 agent-runtime 内部端口暴露，gateway 显式返回 404，需要抓取时在 compose 网络内直连 `agent-runtime:8000/metrics`。

Hub Server 以 ASGI/uvicorn（`uvicorn hub_server.asgi:app`）运行，同一 8000 端口提供 MCP（`/mcp`、`/sse`、`/messages/`）与 FastAPI `/api`、`/health`。gateway/nginx 对 MCP 路径关闭 `proxy_buffering`/缓存并把读写超时放大到 3600s（SSE 长连接）；MCP 客户端可经 gateway `http://<主机>:8080/mcp` 访问，或本地直连 Hub Server `:8001/mcp`。数据放在命名卷 `db-data` 里，首次初始化时 `deploy/postgres/init/` 下的脚本会建出 `agent_runtime` 库；agent 工作区放在命名卷 `agent-runtime-workspaces`（挂到 agent-runtime 容器 `/data/workspaces`，默认不启用工作区工具）。启用后 sandbox 按 `volume-subpath=<user_id>/workspaces/<workspace_id>` 只把当前工作区目录挂进工作区容器，同工作区的会话共享挂载，其他工作区不可见。

`sandbox` 与 `agent-runtime` 独立启动；sandbox 不可达时工作区工具返回错误，聊天/知识库/技能继续。**升级顺序**：先升级 `sandbox`（要求请求携带 `workspace_id`），再升级 `agent-runtime`（发送它）；sandbox 只接受工作区作用域，不保留旧会话作用域，滚动升级窗口内旧 agent 的工作区工具会失败，不会回退到进程内执行。`sandbox` 不向宿主机发布端口，只允许 compose 网络内携带 `X-Sandbox-Token` 的请求；它挂载 `/var/run/docker.sock` 以创建工作区容器，这是高权限接口（等同于宿主机 Docker 控制权），只应在受信任的宿主机部署。`agent-runtime` 本身不持有 Docker socket。

知识库上传链路：单文件 ≤20MB、批量 ≤10 文件/20MB，gateway nginx `client_max_body_size 25m`、`proxy_read_timeout` / `proxy_send_timeout` 300s。异步入库由 `kb-worker` 执行，页面只创建任务；worker 启动失败或 embedding 未配置不会阻塞 `gateway`/`agent-runtime` 启动，任务会进入 failed 并记录原因。

### 流式输出与代理

agent-runtime 的 `POST /api/agents/{agent_name}/chat/stream` 返回 `text/event-stream`（SSE）。gateway/nginx 为该路径单独配置了正则 location：关闭 `proxy_buffering` / `proxy_cache`，`proxy_read_timeout` / `proxy_send_timeout` 放大到 3600s，其余 `/api` 规则不变。修改 `gateway/nginx/default.conf.template` 后需重建或重启 gateway 才生效。

- **必须关闭代理缓冲**：nginx（以及任何外层反向代理/CDN）缓冲该响应时，SSE 分帧会被攒成整块，前端表现为“等待很久后一次性出现全文”，即假流式。
- **超时要求**：长回复、多轮工具调用与 planning 编排可能持续数分钟到数十分钟；读/写超时必须明显大于单次运行时长（当前 3600s），不能被 server 级默认的 300s 或外层代理的短超时截断。
- **上游要求**：agent-runtime 需在响应头带 `X-Accel-Buffering: no` / `Cache-Control: no-cache`，并在每个事件后刷新输出；上游自身缓冲同样会造成假流式。
- **压缩**：对 `text/event-stream` 开启 gzip 也会把分帧攒起来，中间层应关闭该路径的压缩。

用 `curl -N`（禁用客户端缓冲）观察分帧，正常应看到 `event:` / `data:` 逐条到达：

```bash
curl -N -sS -X POST "http://localhost:8080/api/agents/general/chat/stream" \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -H "Accept: text/event-stream" \
  -d '{"message":"写一段两百字介绍"}'
```

排障（现象：一次性到达或连接中途断开）：

1. **代理缓冲**：确认请求命中流式 location（可看 `docker compose exec gateway nginx -T` 或访问日志），且 `proxy_buffering off;` 生效；逐层检查是否还有 CDN / 负载均衡 / 外层 nginx 在缓冲。
2. **压缩**：确认中间层没有对 `text/event-stream` 做 gzip（压缩依赖攒够块才输出）。
3. **上游未 flush**：直连 agent-runtime（容器内 8000 端口）用同样的 `curl -N` 验证；若直连仍一次性到达，问题在应用侧（生成器未逐事件 yield / flush）。
4. **超时与心跳**：空闲超过各级代理的读超时会断开；后端每 15s 的 `: ping` 注释心跳用于保活，若仍断开需核对每一级的 read timeout。

### 常用运维命令

```bash
docker compose build agent-runtime kb-worker
docker compose up -d kb-worker
docker compose logs -f --tail=50 kb-worker

docker compose up -d db                        # 只起数据库（本地开发/跑测试用）
docker compose logs -f hub-server tool-bridge agent-runtime gateway # 看日志（后端均为 uvicorn）
docker compose down                            # 停止并删除容器（数据卷保留）
docker compose down -v                         # 连数据卷一起删（清空全部数据）

# 只改 agent 时：重建并重启 agent-runtime
docker compose build agent-runtime && docker compose up -d agent-runtime
docker compose logs -f agent-runtime

# 健康检查（容器内）
docker compose exec -T agent-runtime python -c \
  "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/health').read())"
```

### 清理过期 agent 数据

（宿主机能访问 5432 时，在仓库根执行；先加 `--dry-run` 只看将删除的路径）

```bash
AGENT_RUNTIME_DATABASE_URL='postgresql+asyncpg://agent_hub:agent_hub_dev@127.0.0.1:5432/agent_runtime' \
AGENT_RETENTION_DAYS=30 \
uv run python scripts/cleanup_agent_data.py --dry-run

# 确认后去掉 --dry-run 实际删除
AGENT_RUNTIME_DATABASE_URL='postgresql+asyncpg://agent_hub:agent_hub_dev@127.0.0.1:5432/agent_runtime' \
AGENT_RETENTION_DAYS=30 \
uv run python scripts/cleanup_agent_data.py
```

- 脚本**不再删除仍存在的用户工作区目录**，无论目录 mtime 多旧；只清理：已不在 `workspaces` 表中且超过保留期的孤儿工作区目录 `<root>/<user>/workspaces/<id>`，以及超过保留期且数据库会话已不存在的旧按会话目录（过期会话数据）。
- 预创建后一直未发送的空会话（`sessions` 表无任何消息且早于保留期）会被删除；报告里的 `empty_sessions` / `empty_sessions_removed` 给出明细与数量。
- 工作区内不属于当前会话的过期 `pasted/<session_id>/` 目录（会话已移动、已删除或被清理）会被回收，计数见 `pasted_removed`；仍归属当前工作区会话的粘贴附件永不删除。
- 数据库中的过期运行/事件/FileStore 文件仍由 `purge_older_than` 处理；`--dry-run` 同时报告数据库与文件系统的计划操作，但不修改任何数据。
- 旧按会话目录（`<root>/<user>/<session_id>/`）不属于任何现有工作区，脚本只在“会话已不存在且超过保留期”时才会回收；需要保留或立即清理时由运维手动备份/删除。

> compose 的工作区在命名卷 `agent-runtime-workspaces` 内；脚本默认清理 `AGENT_WORKSPACE_ROOT` 指向的宿主机目录。要清理容器卷内工作区，需把 `AGENT_WORKSPACE_ROOT` 指向可访问的宿主机路径，或在容器内运行同一脚本。

### 会话搜索、导出与只读分享（变更 K）

- **迁移**：Agent Runtime 新迁移 revision `f2b3c4d5e6a7`（`add session_share_links`，基于 `e1f2a3b4c5d6`）创建 `session_share_links` 表；已有部署需执行 `uv run alembic -c agent-runtime/agent_runtime/alembic.ini upgrade head`（或 compose 的迁移服务）后再启动新代码。
- **分享链接语义**：令牌为 `secrets.token_urlsafe(32)`，数据库只存 SHA-256 哈希；明文仅在创建响应返回一次。链接是**持有者能力**：创建时校验 editor+，之后工作区成员变更不会自动吊销，需要显式 `DELETE .../share-links/<id>`、等待过期或删除父会话（外键级联删除）。请把链接视为敏感凭据，不要发到不受控渠道。
- **过期与清理**：已过期但未撤销的链接行仍保留在表中供审计/列表查看；公开访问统一 404。清理过期会话/会话级联删除时，关联分享链接由 `ON DELETE CASCADE` 一并删除；`scripts/cleanup_agent_data.py` 删除过期会话时同样生效。
- **公开入口**：`GET /api/shared/sessions/<token>` 无鉴权，经 gateway `/api` 前缀直达 Agent Runtime；gateway/nginx 无需额外配置。公开页路由 `/shared/:token` 由前端静态资源提供（SPA fallback），不显示登录态顶栏。
- **导出**：仅 viewer+ 可调用；生成内容在服务端完成脱敏（不含审批令牌/内部字段），响应为附件下载。搜索/导出/分享不需要新增环境变量。

## 管理员配置（/settings、/prompts、/users）

顶栏主航只保留对话 / 简历工作台 / 技能 / 知识库；点击右上角头像打开菜单，管理员可见「模型配置」「提示词版本」「观测与用量」「用户管理」「反馈回归用例」「记忆」「退出登录」，普通用户看不到管理项，非管理员访问由路由守卫送回 `/agents/chat`。

### /feedback-regression（管理员）

从点踩反馈整理回归用例：裁剪对话上下文、填写参考答案与确定性规则（完全相等 / 包含 / 正则匹配），本地验证旧回答失败且参考答案通过后导出带 `expected` 的 JSONL。后端导出接口仍返回 `expected: null`，页面只在浏览器端生成并下载经人工确认的用例。

### /settings（管理员）

全局模型配置，单份存 PostgreSQL：

- **供应商下拉**：DeepSeek / GLM / 自定义。选 DeepSeek 或 GLM 时 `base_url` 自动填充并只读；选自定义可手填任意 OpenAI 兼容地址。切换供应商后需要重新填写 API Key（旧 Key 通常对新供应商无效）。
- **预设目录**：由后端单一来源提供（`/api/model-config/providers`），含显示名、默认地址、是否支持思考等级、内置模型清单；`provider` 随配置落库，历史配置按 `base_url` 推导。
- **测试连接并拉取模型**：请求 `{base_url}/models`；成功后才能从下拉框选模型，**未填 Key 时按钮禁用**。供应商返回 `401/403` 时提示“密钥无效或无权限”，**不兜底**；返回 `404/405` 或 `200` 空列表时，DeepSeek/GLM 使用内置模型清单兜底（页面提示“使用内置模型清单”）；网络失败/`5xx` 报错，不兜底。
- **上下文窗口**：由供应商 `/models` 返回的 `context_window` 自动获取并随模型选项保存；取不到时按已知模型/供应商预设兜底。设置页只读展示自动值，**不需要手动填写**。
- **模型列表持久化**：最终列表（实时或兜底）写入 `model_configs.model_options`，因此**非管理员用户、以及刷新页面之后**，会话切换控件仍能选到多个模型。
- **思考等级**：DeepSeek/自定义显示默认 / low / high / max；**GLM 不支持，页面隐藏**，保存与会话覆盖时清空，agent 侧也会强制不发送 `reasoning_effort`。
- 保存成功即对所有用户与新建会话生效。

> 截图位：`docs/screenshots/settings.png`（待补）

### /prompts（管理员）

提示词版本与 A/B 实验管理（Agent Runtime）：按 agent 展示当前发布版本与活动实验，支持从文本或 preset 创建草稿、编辑/删除草稿、发布、回滚（重新发布历史版本）以及创建/启动/停止/删除实验。发布/回滚自动归档旧发布版本并停止该 agent 的活动实验；启动/停止/发布后对应 agent 的运行时提示词缓存立即失效。管理操作写入 `audit_logs`（`prompt.*`）。多 worker 部署下其他进程的缓存最迟 5 秒（TTL）后更新；直接改库不会触发其他进程缓存失效。

### /users（管理员）

用户列表、角色切换（user/admin）、删除用户（二次确认）。不能改/删自己，且系统至少保留一个管理员。

> 截图位：`docs/screenshots/users.png`（待补）

### 会话级覆盖

对话页与简历页头部有“模型 / 思考”两个下拉（仅在全局配置已保存时显示）。改动只写当前会话的覆盖（`PATCH .../model-config`），其他会话与全局配置不受影响；“新建会话”回到全局值；尚未发消息（没有会话）时控件禁用。全局供应商不支持思考等级（如 GLM）时，控件只显示模型选择。

### Key 的存储与回退

- API Key 用 Fernet 加密落库，密钥从 `JWT_SECRET` 的 SHA-256 派生；任何接口都不回传明文，管理页只显示前 4 位 + `****`。
- 从未在页面保存过配置（或配置缺 Key）时，agent 回退环境变量 `DEEPSEEK_API_KEY` + `deepseek-chat`。
- **轮换 `JWT_SECRET` 后旧 Key 解不开**：配置按“未设置”处理并回退环境变量，需要在 `/settings` 重新保存一次 API Key（服务日志会提示解密失败）。
- `/api/model-config/current` 含明文 Key，只供 agent 经 Tool Bridge 内部读取。它要求有效用户令牌，但**不是浏览器接口**：Vite dev proxy / gateway 只暴露 `/api/model-config/options`（不含 Key），compose 也不发布 Hub Server / Tool Bridge 端口。不要把 `/current` 暴露到任何入口。
- 删除用户会级联删除 Hub Server 库内的简历/令牌/订单；agent 库里的聊天会话不会被物理删除，但该用户令牌立即失效、会话不可访问（跨库清理需要服务间凭证，暂未实现）。

## 数据库

- PostgreSQL 17 + pgvector，由 `deploy/docker-compose.yml` 的 `db` 服务提供（镜像 `pgvector/pgvector:pg17`，`127.0.0.1:5432`，数据放命名卷；与 `postgres:17` 同主版本，换镜像不丢数据；知识库 RAG 需要 `vector` 扩展）。Hub Server 用 `hub_server` 库；`deploy/postgres/init/01-create-agent-runtime-db.sql` 会在首次初始化时额外建出 `agent_runtime` 库（给 Agent Runtime）。
- 表结构由 Alembic 管理（`hub-server/hub_server/alembic.ini` + `alembic/`），应用启动不再建表，只检查 `alembic_version` 表存在，没有就报错退出，提示先执行迁移。
- 改了模型后用 `uv run alembic -c hub-server/hub_server/alembic.ini revision --autogenerate -m "…"` 生成迁移，人工检查后提交；连接串可用 `-x url=…` 覆盖（其次 `HUB_SERVER_DATABASE_URL` 环境变量，最后默认值）。

## 环境变量

本表是环境变量的唯一权威来源。`docs/agent-framework.md` 不再维护重复表格。

| 变量 | 服务 | 默认值 | 说明 |
|---|---|---|---|
| `JWT_SECRET` | Hub Server | 无（未设置则每个进程随机） | 签名密钥，至少 32 字节。本地放 `.env.local`、Compose 放 `deploy/.env`；**必须固定**，否则各 worker/重启后互不认可令牌。模型 Key 的 Fernet 密钥由它派生，**更换后需在 `/settings` 重存 Key** |
| `HUB_SERVER_DATABASE_URL` | Hub Server | `postgresql+asyncpg://agent_hub:agent_hub_dev@127.0.0.1:5432/hub_server` | SQLAlchemy 异步连接串 |
| `PROVIDER_PRESET_BASE_URLS` | Hub Server | 无 | JSON，覆盖预设供应商的 base_url（测试/代理用，如 `{"glm":"http://127.0.0.1:9099"}`）；生产无需设置 |
| `HUB_SERVER_MCP_URL` | Tool Bridge | `http://127.0.0.1:8001/mcp` | Hub Server 的 MCP 地址 |
| `TOOL_BRIDGE_WORKERS` | Tool Bridge | `2` | uvicorn 进程 worker 数（compose 的 `command` 使用）；每个 worker 独立一个 MCP 池 |
| `MCP_POOL_MAX_SESSIONS` | Tool Bridge | `100` | 单 worker 进程内 MCP 会话池上限；`0` = 关闭复用（每次新建，回滚/排障开关） |
| `MCP_POOL_IDLE_SECONDS` | Tool Bridge | `300` | 池内空闲会话回收秒数；超过后关闭、下次调用重建 |
| `MCP_POOL_MAX_PER_TOKEN` | Tool Bridge | `1` | 每个 `(MCP URL, token)` 的最大会话数；默认同一 token 串行复用 |
| `MCP_POOL_ACQUIRE_TIMEOUT` | Tool Bridge | `10` | 等待可用会话的超时（秒）；超过后返回 503 `mcp_pool_busy`，`0` = 不超时 |
| `TOOL_BRIDGE_CREDENTIALS` | Tool Bridge（命令行） | `~/.agent_hub_tool_bridge_credentials.json` | 命令行保存令牌的文件 |
| `AGENT_RUNTIME_DATABASE_URL` | Agent Runtime | `postgresql+asyncpg://agent_hub:agent_hub_dev@127.0.0.1:5432/agent_runtime` | agent 库的 SQLAlchemy 连接串 |
| `DEEPSEEK_API_KEY` | Agent Runtime | 无 | 未在 `/settings` 保存模型配置时的回退 Key（模型回退 `deepseek-chat`）；未配置也能启动，首次聊天返回 502 提示去配置 |
| `DEEPSEEK_MODEL` | Agent Runtime | `deepseek-chat` | 回退配置及后台辅助调用（如 memory 提炼、知识库关注判定）使用的模型名 |
| `DEEPSEEK_BASE_URL` | Agent Runtime | `https://api.deepseek.com` | 后台辅助判定（知识库关注检查）使用的 DeepSeek 基地址 |
| `TOOL_BRIDGE_URL` | Agent Runtime | `http://127.0.0.1:8002` | Tool Bridge 的 REST 地址（agent 的工具调用都发到这里） |
| `HUB_SERVER_URL` | Agent Runtime | `http://127.0.0.1:8001` | Hub Server 地址（agent 透传鉴权时调 `/api/auth/me`） |
| `AGENT_WORKSPACE_ROOT` | Agent Runtime | `/tmp/agent-hub-workspaces` | 工作区根目录，布局 `<user_id>/workspaces/<workspace_id>`；compose 挂命名卷 |
| `AGENT_WORKSPACE_TOOLS_ENABLED` | Agent Runtime | `false` | 是否向模型暴露 Terminal/FileEditor/Glob/Grep；开启后由 sandbox 容器执行 |
| `AGENT_WORKSPACE_SANDBOX_URL` | Agent Runtime | 无（compose 为 `http://sandbox:8000`） | sandbox 内部工具 API 地址；启用工作区工具时必须配置 |
| `AGENT_WORKSPACE_SANDBOX_TOKEN` | Agent Runtime | 无 | 内部服务令牌，须与 sandbox 的 `SANDBOX_TOKEN` 一致 |
| `AGENT_WORKSPACE_SANDBOX_TIMEOUT` | Agent Runtime | `30` | 调用 sandbox 内部 API 的 HTTP 超时（秒） |
| `AGENT_MAX_FILE_BYTES` | Agent Runtime | `1048576` | 单文件上限（字节） |
| `AGENT_MAX_WORKSPACE_BYTES` | Agent Runtime | `20971520` | 单工作区总量上限（字节） |
| `AGENT_MAX_WORKSPACE_FILES` | Agent Runtime | `1000` | 单工作区文件数上限 |
| `AGENT_FILE_REF_MAX_FILES` | Agent Runtime | `5` | 单条消息最多引用的工作区文件数 |
| `AGENT_FILE_REF_MAX_BYTES` | Agent Runtime | `65536` | 单个引用文件最大字节数 |
| `AGENT_FILE_REF_TOTAL_BYTES` | Agent Runtime | `131072` | 单条消息引用文件总字节上限 |
| `AGENT_CHAT_IMAGE_MAX_COUNT` | Agent Runtime | `4` | 单条聊天消息最多携带的图片附件数（1-10）；图片资产仍受 `AGENT_IMAGE_MAX_BYTES` 与资产上传 2MB 上限约束 |
| `AGENT_IMAGE_MAX_BYTES` | Agent Runtime | `5242880` | 单张图片资产大小上限（字节，默认 5 MiB）；聊天图片附件仍另受单文件 2MB 上限约束 |
| `AGENT_ASSET_SIGNING_KEY` | Agent Runtime | 空（回退 `JWT_SECRET` 派生） | 可信图片资产 URL 签名独立密钥；为空时从 `JWT_SECRET` 派生 |
| `AGENT_ASSET_URL_TTL` | Agent Runtime | `600` | 签名图片 URL 有效期（秒，1-3600） |
| `AGENT_ASSET_MAX_COUNT` | Agent Runtime | `50` | 每用户可信资产数量上限 |
| `AGENT_ASSET_MAX_BYTES` | Agent Runtime | `52428800` | 每用户可信资产总字节上限（默认 50 MiB） |
| `AGENT_SESSION_REF_MAX_SESSIONS` | Agent Runtime | `3` | 单条消息最多引用的其他会话数（≥1）；超出返回 400 `invalid_session_ref` |
| `AGENT_SESSION_REF_MAX_MESSAGES` | Agent Runtime | `12` | 「引用最近对话」模式下每个被引用会话最多读取的最近消息条数（≥1）；自定义消息选择不受此条数限制，仍受字符预算约束 |
| `AGENT_SESSION_REF_MAX_CHARS` | Agent Runtime | `4000` | 每个被引用会话注入的字符预算（≥1）；超出时从最近消息向前截断并标记 `truncated` |
| `AGENT_SESSION_REF_TOTAL_CHARS` | Agent Runtime | `8000` | 单条消息所有会话引用合计字符预算（≥1）；超出时按新到旧保留并标记 `truncated` |
| `AGENT_TERMINAL_TIMEOUT` | Agent Runtime | `30` | 终端命令超时秒数 |
| `AGENT_TERMINAL_OUTPUT_LIMIT` | Agent Runtime | `65536` | 终端输出截断字节数 |
| `AGENT_TOOL_CACHE_TTL` | Agent Runtime | `60` | 只读工具结果缓存 TTL（秒，≤0 关闭）；工具发现缓存仍按 `RestMcpProxySource(ttl=60)` 独立工作 |
| `AGENT_TOOL_CACHE_MAX_ENTRIES` | Agent Runtime | `256` | 进程内读缓存/幂等缓存的容量上限（LRU，1-4096） |
| `AGENT_TOOL_TIMEOUT_SECONDS` | Agent Runtime | `60` | 单次工具调用超时（秒）；`ToolSpec.timeout_seconds` 可覆盖，≤0 表示不设超时 |
| `AGENT_TOOL_MAX_ATTEMPTS` | Agent Runtime | `3` | 只读/显式幂等工具遇到瞬态传输错误或超时的最大尝试次数（1-10）；非幂等写固定 1 次 |
| `AGENT_TOOL_BACKOFF_BASE_SECONDS` | Agent Runtime | `0.2` | 工具重试指数退避基数（秒） |
| `AGENT_TOOL_BACKOFF_MAX_SECONDS` | Agent Runtime | `2.0` | 工具重试退避上限（秒） |
| `AGENT_MCP_EXTRA_HEADERS_JSON` | Agent Runtime | 空 | JSON 对象字符串值映射，附加到发往 Tool Bridge 的请求头；用户 JWT 始终覆盖 `Authorization`；当前 Tool Bridge 不向上游 MCP 转发任意头（兼容别名 `AGENT_MCP_EXTRA_HEADERS`） |
| `AGENT_LLM_TIMEOUT_SECONDS` | Agent Runtime | `60` | 单次模型调用总超时（秒）；流式调用用于握手/空闲超时 |
| `AGENT_LLM_MAX_ATTEMPTS` | Agent Runtime | `3` | 单个模型最大尝试次数（含首次） |
| `AGENT_LLM_BACKOFF_BASE_SECONDS` | Agent Runtime | `0.5` | 模型调用重试指数退避基数（秒） |
| `AGENT_LLM_BACKOFF_MAX_SECONDS` | Agent Runtime | `8` | 模型调用重试退避上限（秒） |
| `AGENT_LLM_FALLBACK_ENABLED` | Agent Runtime | `true` | 主模型重试耗尽后是否允许切换到 `fallback_models` 中的备用模型 |
| `AGENT_QUOTA_ENFORCEMENT_ENABLED` | Agent Runtime | `true` | 是否启用租户 token 配额拦截；关闭后仍记录 `llm_usage`，但不拦截运行 |
| `AGENT_OPENAPI_TOOLS_JSON` | Agent Runtime | 空 | 内联 OpenAPI 3 JSON 文档，注册为 OpenAPI 工具源（与 `_URL` 二选一） |
| `AGENT_OPENAPI_TOOLS_URL` | Agent Runtime | 空 | OpenAPI 3 文档 URL，按需拉取；当前不实现 OAuth2/外链 `$ref` |
| `AGENT_OPENAPI_BASE_URL` | Agent Runtime | 空 | 覆盖 OpenAPI `servers[0].url` 的请求基地址 |
| `AGENT_OPENAPI_AUTH_HEADER` | Agent Runtime | `Authorization` | OpenAPI 认证头名称；`Authorization` 且令牌无 `Bearer ` 前缀时自动补前缀 |
| `AGENT_OPENAPI_AUTH_TOKEN` | Agent Runtime | 空（回退 `OPENAPI_AUTH_TOKEN`） | OpenAPI 认证令牌（显式配置，不读取用户 JWT） |
| `AGENT_OPENAPI_HEADERS_JSON` | Agent Runtime | 空 | OpenAPI 请求附加静态头（JSON 对象，字符串值） |
| `AGENT_OPENAPI_TIMEOUT_SECONDS` | Agent Runtime | `30` | OpenAPI 请求超时（秒） |
| `AGENT_OPENAPI_ALLOW` | Agent Runtime | 空 | OpenAPI 工具名 allow 列表（逗号分隔，大小写敏感）；别名 `AGENT_OPENAPI_TOOLS_ALLOW` |
| `AGENT_OPENAPI_DENY` | Agent Runtime | 空 | OpenAPI 工具名 deny 列表（逗号分隔，大小写敏感，优先于 allow）；别名 `AGENT_OPENAPI_TOOLS_DENY` |
| `AGENT_MAX_DELEGATE_DEPTH` | Agent Runtime | `2` | delegate 最大深度 |
| `AGENT_APPROVAL_TIMEOUT` | Agent Runtime | `600` | 工具审批等待超时（秒）；超时按拒绝恢复图并继续 |
| `AGENT_APPROVAL_TOKEN_KEY` | Agent Runtime | 空（回退 `JWT_SECRET`） | 审批等待期间保存用户令牌的 Fernet 加密密钥；决策/超时后清除 |
| `AGENT_APPROVAL_DETAIL_MAX_CHARS` | Agent Runtime | `8192` | 审批详情（完整命令/变更预览）单值上限；凭据字段仍脱敏 |
| `AGENT_PROMPT_SECURITY_ENABLED` | Agent Runtime | `true` | 安全策略与审批底线总开关；数据块封装始终开启作为安全基线 |
| `AGENT_PROMPT_SECURITY_APPROVAL_FLOOR` | Agent Runtime | `true` | 本轮受不可信内容影响时，终端/文件编辑/删除类工具强制审批 |
| `AGENT_SINK_POLICY_ENABLED` | Agent Runtime | `true` | 工具 sink 策略总开关；关闭后恢复上一轮行为 |
| `AGENT_SINK_POLICY_ALLOWED_DOMAINS` | Agent Runtime | 空 | 出口域名 allow 列表（逗号分隔）；为空表示不限制 |
| `AGENT_SINK_POLICY_DENIED_DOMAINS` | Agent Runtime | 空 | 出口域名 deny 列表（逗号分隔），优先于 allow |
| `AGENT_SINK_POLICY_SEARCH_MAX_QUERY_CHARS` | Agent Runtime | `2048` | 搜索查询长度上限，超限升级审批 |
| `AGENT_OUTPUT_SAFETY_ENABLED` | Agent Runtime | `true` | 输出安全总开关（脱敏 + 审核 + 流式脱敏）；关闭后不做输出处理但引用校验仍按自身开关执行 |
| `AGENT_OUTPUT_MODERATION_ENABLED` | Agent Runtime | `true` | 输出审核检查开关（禁用词/模式、密钥探测、长度、外部审核）；关闭时脱敏仍生效 |
| `AGENT_OUTPUT_MODERATION_ACTION` | Agent Runtime | `block` | 审核动作：`block`（替换为安全拒绝文案）/ `redact`（替换/截断）/ `warn`（仅记录） |
| `AGENT_OUTPUT_BLOCKLIST_TERMS` | Agent Runtime | 空 | 输出禁用词，逗号分隔，大小写不敏感 |
| `AGENT_OUTPUT_BLOCKLIST_PATTERNS` | Agent Runtime | 空 | 输出禁用正则，换行（或字面量 `\n`）分隔；启动时校验合法性 |
| `AGENT_OUTPUT_MAX_CHARS` | Agent Runtime | `0` | 输出长度上限（字符）；`0` = 不限制 |
| `AGENT_OUTPUT_MODERATION_ENDPOINT` | Agent Runtime | 空 | 可选外部审核端点 `http(s)` URL；`POST {"text", session_id?, run_id?, agent?, user_id?}`，返回 `{"flagged": bool, "categories"?, "reason"?}` |
| `AGENT_OUTPUT_MODERATION_API_KEY` | Agent Runtime | 空 | 外部审核端点 Bearer 令牌（仅经 `Authorization` 发送，不落日志） |
| `AGENT_OUTPUT_MODERATION_TIMEOUT` | Agent Runtime | `5` | 外部审核超时秒数（≥0.1） |
| `AGENT_OUTPUT_MODERATION_FAILURE_MODE` | Agent Runtime | `open` | 外部审核超时/异常策略：`open` 降级放行并标记 degraded；`closed` 拦截回复 |
| `AGENT_OUTPUT_REDACTION_ENABLED` | Agent Runtime | `true` | 输出 PII/密钥脱敏总开关 |
| `AGENT_OUTPUT_REDACTION_CATEGORIES` | Agent Runtime | `api_key,jwt,password,email,phone,cn_id,credit_card` | 启用的脱敏类别（逗号分隔）；`none` 表示全部关闭 |
| `AGENT_OUTPUT_REDACT_TOOL_OBSERVATIONS` | Agent Runtime | `false` | 是否在工具观察进入模型上下文/事件前也执行脱敏 |
| `AGENT_CITATIONS_MODE` | Agent Runtime | `warn` | 引用校验模式：`off` / `warn`（只记录事件与元数据）/ `strict`（重试一次，仍缺失追加提示） |
| `AGENT_CITATIONS_REQUIRE_FOR_TOOLS` | Agent Runtime | `true` | 当知识库/搜索工具返回来源时自动要求引用（请求/agent 可用 `require_citations` 覆盖） |
| `AGENT_CITATIONS_RETRIES` | Agent Runtime | `1` | `strict` 模式引用纠正重试次数（0..3） |
| `AGENT_MEMORY_ENABLED` | Agent Runtime | `true` | 是否允许 memory 注入与提炼的总开关（用户可在页面关闭） |
| `AGENT_MEMORY_EXTRACTION_ENABLED` | Agent Runtime | `true` | 是否在成功 run 后后台提炼 memory |
| `AGENT_CONTEXT_WINDOW` | Agent Runtime | 空 | 覆盖模型上下文窗口（token）；为空时用模型配置/供应商预设/保守默认值 |
| `AGENT_SESSION_TITLE_ENABLED` | Agent Runtime | `true` | 首轮成功后是否自动生成会话标题；关闭时不调用标题模型，回退与手动改名仍可用 |
| `AGENT_SESSION_TITLE_MAX_CHARS` | Agent Runtime | `30` | 自动生成标题的最大字符数（≥1）；手动改名固定允许 1..80 字符 |
| `AGENT_SESSION_TITLE_TIMEOUT` | Agent Runtime | `10` | 标题生成调用超时（秒，≥1）；超时保留回退标题，不影响聊天响应 |
| `AGENT_TOPIC_SUGGESTIONS_ENABLED` | Agent Runtime | `true` | 普通对话完成后是否用当前模型生成话题推荐；关闭时不调用推荐模型，仅影响 `suggested_actions` |
| `AGENT_TOPIC_SUGGESTIONS_TIMEOUT` | Agent Runtime | `5` | 话题推荐生成调用超时（秒，≥1）；超时返回空推荐，不影响聊天响应与输入 |
| `AGENT_TOPIC_SUGGESTIONS_MAX` | Agent Runtime | `3` | 单次回复最多返回的话题推荐数量（≥1） |
| `AGENT_RETENTION_DAYS` | Agent Runtime | `30` | 运行/事件/文件/过期会话数据的保留天数；不删除仍存在的用户工作区 |
| `AGENT_OTEL_ENABLED` | Agent Runtime | `false` | 是否启用 OpenTelemetry OTLP/HTTP tracing；关闭时所有 span/传播为 no-op |
| `AGENT_OTEL_SERVICE_NAME` | Agent Runtime | `agent-runtime` | tracing 的 `service.name` |
| `AGENT_OTEL_EXPORTER_OTLP_ENDPOINT` | Agent Runtime | 空 | OTLP/HTTP collector 基地址（如 `http://otel-collector:4318`，自动追加 `/v1/traces`）；启用但为空时使用 `http://localhost:4318` |
| `AGENT_METRICS_ENABLED` | Agent Runtime | `true` | 是否记录 Prometheus 指标并暴露内部 `GET /metrics`；关闭后返回 404；`/metrics` 不经 gateway 暴露 |
| `AGENT_MAX_TOTAL_LLM_CALLS` | Agent Runtime | `32` | 单次编排的总模型调用上限 |
| `AGENT_MAX_HANDOFFS` | Agent Runtime | `3` | 单次编排 handoff 上限 |
| `AGENT_MAX_SESSION_SKILLS` | Agent Runtime | `10` | 单会话最多绑定技能数 |
| `AGENT_SKILL_INLINE_BYTES` | Agent Runtime | `16384` | 技能正文内联 prompt 的字节预算；`0` = 全部按需 `load_skill` |
| `AGENT_SKILL_BODY_BYTES` | Agent Runtime | `65536` | 单个 `SKILL.md` 正文上限（字节） |
| `AGENT_SKILL_MAX_PACKAGE_BYTES` | Agent Runtime | `5242880` | 技能包（zip）上限（字节） |
| `AGENT_SKILL_MAX_FILE_BYTES` | Agent Runtime | `1048576` | 技能包单文件上限（字节） |
| `AGENT_SKILL_MAX_FILES` | Agent Runtime | `50` | 技能包文件数上限 |
| `AGENT_SKILL_MAX_UNCOMPRESSED_BYTES` | Agent Runtime | `10485760` | 技能包解压后总大小上限（字节） |
| `AGENT_EMBEDDING_BASE_URL` | Agent Runtime | 空 | 可选 embedding 地址（如 `http://ollama:11434/v1`）；空 = 知识库不可用，不阻塞启动 |
| `AGENT_EMBEDDING_API_KEY` | Agent Runtime | 空 | embedding API Key（Ollama 不需要） |
| `AGENT_EMBEDDING_MODEL` | Agent Runtime | `bge-m3` | embedding 模型名 |
| `AGENT_EMBEDDING_DIM` | Agent Runtime | `1024` | BGE-M3 向量维度 |
| `AGENT_EMBEDDING_TIMEOUT` | Agent Runtime | `180` | 单次 embedding 超时（秒；首次冷启动可能几十秒） |
| `AGENT_EMBEDDING_BATCH_SIZE` | Agent Runtime | `32` | 入库时每批文本数 |
| `AGENT_KB_HYBRID_ENABLED` | Agent Runtime / kb-worker | `true` | 混合检索总开关；`false` 时仅用向量腿召回（重排若已配置仍生效），用于回滚/排障 |
| `AGENT_KB_HYBRID_CANDIDATES` | Agent Runtime / kb-worker | `20` | 每腿候选数默认值（1-100）；请求 `candidate_limit` 可覆盖，小于 `top_k` 时按 `top_k` |
| `AGENT_KB_RRF_K` | Agent Runtime / kb-worker | `60` | RRF 常数（≥1），越大越弱化名次差异 |
| `AGENT_KB_QUERY_TOP_TOKENS` | Agent Runtime / kb-worker | `32` | 查询侧 jieba IDF 选词上限（1-64），超出时只保留权重最高的词 |
| `AGENT_KB_MAX_CHUNKS_PER_DOCUMENT` | Agent Runtime / kb-worker | `3` | 融合后每文档候选软配额；`0` = 不限 |
| `AGENT_KB_MAX_CHUNKS_PER_HEADING` | Agent Runtime / kb-worker | `2` | 融合后每标题候选软配额；`0` = 不限 |
| `AGENT_KB_EXHAUSTIVE_RERANK_MAX_CHUNKS` | Agent Runtime / kb-worker | `0` | 小库穷举重排阈值；`0` = 关闭。>0 且已配置重排时，选中库 `ready` 切块总数不超过该值则跳过 top-N 召回、全部重排 |
| `AGENT_RERANK_PROVIDER` | Agent Runtime / kb-worker | `tei` | 重排服务类型：`tei` 或 `infinity`；同一模型下排序效果一致 |
| `AGENT_RERANK_BASE_URL` | Agent Runtime / kb-worker | 空 | 重排服务地址（TEI `http://rerank:80` / Infinity `http://infinity:7997`）；空 = 不重排 |
| `AGENT_RERANK_MODEL` | Agent Runtime / kb-worker | `BAAI/bge-reranker-v2-m3` | TEI/Infinity `/rerank` 使用的模型名，需与服务启动参数一致 |
| `AGENT_RERANK_TIMEOUT` | Agent Runtime / kb-worker | `15` | 单次重排超时（秒，≥1）；超时/异常降级为融合结果 |
| `AGENT_RERANK_MIN_SCORE` | Agent Runtime / kb-worker | `0.0` | 重排最低分（0-1，`0` = 不过滤）；全部低于阈值时返回 200 + 空片段。BGE-M3 对无关查询的重排分可能接近 0，若希望无关查询返回空结果，建议设为 `0.05` 左右 |
| `AGENT_MAX_SESSION_KBS` | Agent Runtime | `5` | 单会话最多绑定知识库数 |
| `AGENT_KB_CHUNK_CHARS` | Agent Runtime | `800` | 切块字符数 |
| `AGENT_KB_CHUNK_OVERLAP` | Agent Runtime | `120` | 硬切重叠字符数 |
| `AGENT_KB_SEARCH_TOP_K` | Agent Runtime | `5` | 默认检索片段数 |
| `AGENT_KB_SEARCH_MIN_SCORE` | Agent Runtime | `0.2` | 余弦相似度阈值 |
| `AGENT_KB_MAX_DOCUMENT_BYTES` | Agent Runtime | `20971520` | 单文档上限（20MB） |
| `AGENT_KB_MAX_CHUNKS` | Agent Runtime | `5000` | 单文档切块上限 |
| `AGENT_KB_PDF_MAX_PAGES` | Agent Runtime | `500` | PDF 页数上限 |
| `AGENT_KB_SHEET_MAX_ROWS` | Agent Runtime | `2000` | 每 sheet / 表格行数上限 |
| `AGENT_KB_SHEET_MAX_COLS` | Agent Runtime | `50` | 每行/列上限 |
| `AGENT_KB_MAX_SHEETS` | Agent Runtime | `50` | 单工作簿 sheet 数上限 |
| `AGENT_KB_DOCX_MAX_BLOCKS` | Agent Runtime | `20000` | Word 段落/表格块上限 |
| `AGENT_KB_BATCH_MAX_FILES` | Agent Runtime | `10` | 单次异步入库最多文件数 |
| `AGENT_KB_BATCH_MAX_BYTES` | Agent Runtime | `20971520` | 单次异步入库总字节上限（20MB） |
| `AGENT_KB_WORKER_POLL_SECONDS` | Agent Runtime | `2` | worker 空队列轮询间隔 |
| `AGENT_KB_JOB_STALE_SECONDS` | Agent Runtime | `1800` | running 任务超过该秒数视为超时并失败 |
| `AGENT_SCHEDULER_ENABLED` | Agent Runtime | `true` | 是否在 agent-runtime 进程内启动后台调度 worker（定时任务 / Webhook 投递 / 批量运行）；测试默认关闭，可只在指定实例关闭 |
| `AGENT_SCHEDULER_POLL_SECONDS` | Agent Runtime | `30` | 调度 worker 空队列轮询间隔（秒，可为小数，最小生效值 0.01） |
| `AGENT_BATCH_MAX_ITEMS` | Agent Runtime | `20` | 单次 `POST /api/batches` 最多条目数（1-100），超出 400 `batch_too_many` |
| `AGENT_WEBHOOK_RATE_LIMIT_PER_MINUTE` | Agent Runtime | `60` | 单个 Webhook 每 60 秒最多触发次数，超出 429 `rate_limited`（带 `Retry-After: 60`） |
| `AGENT_WEB_SEARCH_ENABLED` | Agent Runtime | `true` | 联网搜索总开关；为 `false` 时所有 provider 都不可用 |
| `AGENT_WEB_SEARCH_PROVIDER` | Agent Runtime | `auto` | `auto` / `deepseek` / `tavily`。`auto`：DeepSeek 对话模型用 DeepSeek Search/Fetch，其他模型在配置 Tavily Key 时用 Tavily |
| `AGENT_WEB_SEARCH_DEEPSEEK_API_KEY` | Agent Runtime | 空 | DeepSeek 专用搜索 Key；空则回退 DeepSeek 模型 Key（仅 DeepSeek 对话）或 `DEEPSEEK_API_KEY` |
| `AGENT_WEB_SEARCH_DEEPSEEK_BASE_URL` | Agent Runtime | `https://api.deepseek.com` | DeepSeek Search/Fetch 基地址 |
| `AGENT_WEB_SEARCH_TAVILY_API_KEY` | Agent Runtime | 空（回退 `TAVILY_API_KEY`） | Tavily Key；GLM/custom 等非 DeepSeek 模型联网需要 |
| `TAVILY_API_KEY` | Agent Runtime | 空 | 通用 Tavily Key 回退（`AGENT_WEB_SEARCH_TAVILY_API_KEY` 为空时使用）；部署示例中也会透传 |
| `AGENT_WEB_SEARCH_TAVILY_BASE_URL` | Agent Runtime | `https://api.tavily.com` | Tavily 基地址 |
| `AGENT_WEB_SEARCH_TIMEOUT` | Agent Runtime | `15` | 单次搜索/抓取超时（秒） |
| `AGENT_WEB_SEARCH_COUNT` | Agent Runtime | `5` | 模型未指定 `count` 时的默认结果数 |
| `AGENT_WEB_SEARCH_MAX_COUNT` | Agent Runtime | `10` | 模型可请求的最大结果数（≤10） |
| `AGENT_WEB_FETCH_MAX_CHARS` | Agent Runtime | `12000` | 单次抓取返回给模型的正文上限（字符） |
| `SANDBOX_TOKEN` | Sandbox | `change-me-in-production`（compose） | sandbox 内部服务令牌；生产必须改成随机值 |
| `SANDBOX_IMAGE` | Sandbox | `agent-hub-sandbox:local` | 工作区容器固定镜像 |
| `WORKSPACE_VOLUME` | Sandbox | `agent-hub_agent-runtime-workspaces` | 工作区命名卷名（按 `(user_id, workspace_id)` 挂子目录） |
| `SANDBOX_MAX_CONTAINERS` | Sandbox | `20` | 同时存在的工作区容器上限，超出按 LRU 回收 |
| `SANDBOX_IDLE_SECONDS` | Sandbox | `900` | 容器空闲回收时间（秒） |
| `SANDBOX_MEMORY_MB` | Sandbox | `256` | 每个工作区容器内存上限（MB） |
| `SANDBOX_CPUS` | Sandbox | `1` | 每个工作区容器 CPU 上限 |
| `SANDBOX_PIDS_LIMIT` | Sandbox | `128` | 每个工作区容器进程数上限 |
| `SANDBOX_EXEC_TIMEOUT` | Sandbox | `30` | 单次命令/工具执行超时（秒） |
| `SANDBOX_OUTPUT_LIMIT` | Sandbox | `65536` | 命令输出截断字节数 |
| `LOG_LEVEL` | Sandbox | `INFO` | sandbox 服务日志级别（DEBUG/INFO/WARNING/ERROR） |
| `TEST_DATABASE_URL` | 测试 | `postgresql://agent_hub:agent_hub_dev@127.0.0.1:5432/postgres` | conftest 建库/删库用的管理连接串 |

> 本地开发推荐把 `JWT_SECRET`、`AGENT_RUNTIME_DATABASE_URL`（可选 `DEEPSEEK_API_KEY`）放进仓库根目录的 `.env.local`（已 gitignore），每个终端启动前 `set -a; source .env.local; set +a`。一次性生成、不要每次重新生成，原因见 [`README.md` 的快速开始](../README.md#方式-b本地三进程--前端)。

## 异步与主动执行（定时任务 / Webhook / 批量运行）

- 定时任务、Webhook 投递与批量运行共用 agent-runtime 内置的 `SchedulerWorker`，随 app lifespan 启停，无独立进程与端口；`AGENT_SCHEDULER_ENABLED=false` 可关闭某个实例的轮询（多实例部署时靠数据库 `FOR UPDATE SKIP LOCKED` 保证同一任务/条目只被一个实例领取）。
- 三类异步执行在创建时保存调用者 access JWT 与一份独立的后台 refresh token 的 Fernet 密文（密钥 `AGENT_APPROVAL_TOKEN_KEY`，未设置回退 `JWT_SECRET`），执行前解密并重新调用 Hub Server `/api/auth/me`。**access JWT 过期后**（默认 30 分钟）worker 会用该资源专属 refresh token 自动调 `/api/auth/refresh` 刷新并写回资源行，无需人工重建；只有 refresh token 也失效/被撤销时才记录 `token_expired`（定时任务 PATCH 会补发新凭证）。轮换加密密钥后旧密文同样无法解密，按 `token_expired` 处理。
- 定时任务 cron 按 **UTC** 解释；支持 5 字段标准语法（分 时 日 月 周，含 `*/n`、范围、列表、英文缩写），不支持 `L/W/#/@daily`。每次触发新建会话，指定工作区被删除后回退默认工作区。
- Webhook 明文密钥只在创建响应返回一次；撤销为软删除（`revoked_at`），投递记录保留。触发端点无 JWT，通过 `X-Webhook-Secret` 校验并按 Webhook 每分钟限流。
- 多实例/进程崩溃时，已领取且处于 running 的后台运行不会自动回收（与代理运行类似，可在后续版本补充 stale 清理）；重启后会继续处理仍为 queued 的投递/批次条目。
- 发布前执行 `uv run alembic -c agent-runtime/agent_runtime/alembic.ini upgrade head`（变更 F revision `f8a9b0c1d2e3`）。降级会删除六张新表及其中数据。

## 工作区存储与升级迁移

- **存储布局**：`<AGENT_WORKSPACE_ROOT>/<user_id>/workspaces/<workspace_id>`（0700）。同一工作区的所有会话共享该目录；单文件、工作区总字节与文件数配额按工作区计算。
- **Alembic 回填**：升级 `agent-runtime` 时，迁移会为有会话的每个用户创建默认工作区，并把已有 `sessions.workspace_id` 回填到默认工作区，对话历史保留；没有会话的用户由运行时懒创建。
- **旧目录不迁移、不读取**：本变更**不迁移**旧按会话目录 `<root>/<user_id>/<session_id>/`，新版本也没有兼容路径；升级后这些旧文件不会出现在任何工作区。仓库**不存在**旧文件迁移脚本。确认不再需要后，由运维手动备份/删除旧目录（清理脚本不会删除仍存在的用户工作区）。
- **回滚**：回滚应用并执行 Alembic downgrade（删除 `sessions.workspace_id` 与 `workspaces`）；旧按会话目录从未被改动，回滚后仍按旧路径存在。新工作区目录可保留，或由清理脚本回收孤儿目录。

## 升级：混合检索版本（破坏性清空知识库内容）

升级到带混合检索/重排的版本时，`migrate-agent-runtime` 的 Alembic 迁移会：

- `TRUNCATE kb_chunks, kb_documents, kb_jobs RESTART IDENTITY`：清空知识库文档、切块与入库任务；
- 保留 `knowledge_bases` 与 `session_knowledge_bases`（库定义与绑定关系不丢）；
- 给 `kb_chunks` 增加 `search_text` / `tokenizer_version` 列与全文 GIN / btree 索引。

迁移**不回填旧数据**，升级后旧文档不会出现在检索结果中。必须按以下顺序操作：

```bash
cd deploy
# 1) 先停旧服务，避免旧 worker 在迁移窗口写入缺列的切块
docker compose stop agent-runtime kb-worker
# 2) 运行迁移（db 已启动时只跑一次性服务；未启动会自动拉起 db）
docker compose run --rm migrate-agent-runtime
# 3) 启动新服务（需要 embedding/rerank 时带第二个 -f）
docker compose -f docker-compose.yml -f docker-compose.embedding.yml up -d --build
```

启动后在页面重新上传知识库文档；`GET /api/knowledge/status` 的
`lexical_index.stale_chunks` 应为 0（见下文「全文索引版本与状态」）。

- **全新测试环境替代方案**：不需要保留任何数据时，可 `docker compose down -v`
  删除数据库与工作区卷，再重新启动；效果等同于清空后重建。
- **回滚**：设置 `AGENT_KB_HYBRID_ENABLED=false` 并清空 `AGENT_RERANK_BASE_URL`
  即可退回仅向量检索；需要删除新列时执行 Alembic downgrade。已清空的数据需重新上传。
- 只有测试数据可清空时适用；有真实数据的环境不要执行该迁移。

## 可选：BGE-M3 embedding（NVIDIA GPU）

知识库/RAG 使用独立的 BGE-M3 embedding 服务。它是**可选依赖**：平台启动不连接、不探测、不阻塞；没有 GPU 或服务不可达时，同步接口返回 503、异步入库任务置 failed，Agent Runtime / 技能照常工作。

前置条件：宿主机有 NVIDIA 驱动和 NVIDIA Container Toolkit，且：

```bash
docker run --rm --gpus all nvidia/cuda:12.4.0-base-ubuntu22.04 nvidia-smi
```

启动 embedding 服务（与主 compose 叠加，服务名 `ollama`）：

```bash
cd deploy
docker compose -f docker-compose.yml -f docker-compose.embedding.yml up -d
docker compose exec ollama ollama pull bge-m3
docker compose exec ollama sh -c \
  'curl -s http://127.0.0.1:11434/v1/embeddings -H "Content-Type: application/json" \
   -d "{\"model\":\"bge-m3\",\"input\":\"测试\"}" | head -c 200'
```

> 注意：`ollama` 只定义在 `docker-compose.embedding.yml`。如果只对主 compose 执行 `docker compose up -d --remove-orphans`，它会被当作孤儿容器删除；请始终带两个 `-f` 启动，或避免对主 compose 使用 `--remove-orphans`。

- 默认 `OLLAMA_KEEP_ALIVE=-1`，模型常驻显存（BGE-M3 Q8 约 400MB）。
- 官方 Ollama 源在某些网络下会把 Cloudflare R2 重定向解析成非公网地址；可改用 HF GGUF 导入：

```bash
curl -L -o /tmp/bge-m3-Q8_0.gguf \
  https://huggingface.co/gpustack/bge-m3-GGUF/resolve/main/bge-m3-Q8_0.gguf
docker compose cp /tmp/bge-m3-Q8_0.gguf ollama:/tmp/bge-m3-Q8_0.gguf
docker compose exec ollama sh -c \
  'printf "FROM /tmp/bge-m3-Q8_0.gguf\n" > /tmp/Modelfile && ollama create bge-m3 -f /tmp/Modelfile'
```

- 容器内地址：`http://ollama:11434/v1`；`AGENT_EMBEDDING_MODEL=bge-m3`、`AGENT_EMBEDDING_DIM=1024`。
- 首次请求会加载模型（约几十秒），之后为毫秒级；知识库客户端需要给首次调用留足超时。

### 可选：交叉编码器重排（TEI / Infinity）

重排是质量增强而非必需依赖。未配置 `AGENT_RERANK_BASE_URL` 时跳过重排
（`retrieval.rerank=disabled`）；服务不可达或超时仍返回 200，降级为融合结果
（`retrieval.rerank=unavailable`），不影响检索可用性。

`docker-compose.embedding.yml` 同时定义 `rerank` 服务：TEI 镜像固定为
`ghcr.io/huggingface/text-embeddings-inference:1.8`（小版本固定，避免 `latest` 漂移），
模型 `BAAI/bge-reranker-v2-m3`，使用 `rerank-cache` 命名卷缓存模型，不发布宿主机端口，
仅在 compose 网络内通过 `http://rerank:80` 访问。

```bash
cd deploy
# 与 embedding 一起启动 rerank（TEI 容器内监听 80）
docker compose -f docker-compose.yml -f docker-compose.embedding.yml up -d
# 在 deploy/.env 写入 AGENT_RERANK_BASE_URL=http://rerank:80 后重建/重启两个后端
# 不清空数据卷，可只重启服务：
docker compose -f docker-compose.yml -f docker-compose.embedding.yml up -d
```

- **模型准备**：TEI 首次启动会从 Hugging Face 拉取模型到 `rerank-cache` 命名卷，
  需要一次外网访问；受限网络下可预先在有网环境准备好模型卷或改用本地挂载。拉取失败
  时重排服务不可用，检索只降级重排，不阻断启动。
  离线预置时，把 Hugging Face cache 的 `hub/` 内容复制进 TEI 的 `/data` 缓存
  （TEI 默认 `--huggingface-hub-cache=/data`）：

      docker run --rm -v rerank-cache:/data \
        -v /path/to/.cache/huggingface/hub:/src alpine \
        sh -c 'cp -a /src/. /data/'
- **验证**：`docker compose logs -f rerank` 出现模型加载完成后，检索响应的
  `retrieval.rerank` 应为 `applied`。
- **CPU 备选**：无 GPU 时把镜像换成 CPU 变体
  `ghcr.io/huggingface/text-embeddings-inference:cpu-1.8`（保留 `--model-id`，
  删除 `deploy.resources` 中的 GPU 预留）；CPU 重排是秒级延迟，建议保持较小的
  `candidate_limit`，并保持小库穷举阈值 `AGENT_KB_EXHAUSTIVE_RERANK_MAX_CHUNKS=0`。
- `AGENT_RERANK_MIN_SCORE` 默认 `0.0`（不过滤）；确认模型分数量纲后再调高，全部低于
  阈值时检索返回 200 + 空片段。
- 可选开启小库穷举：把 `AGENT_KB_EXHAUSTIVE_RERANK_MAX_CHUNKS` 设为切块阈值，选中库的
  `ready` 切块总数不超过阈值时跳过 top-N 召回、全部切块参与配额与重排；耗时随切块数
  增长，建议只在 GPU 且知识库较小时开启。

#### Infinity 替代（arm64 / CPU 可用）

Infinity 是 TEI 的替代服务；使用同一个 `BAAI/bge-reranker-v2-m3` 时排序效果一致，
差异主要在延迟/吞吐。它提供 arm64 镜像，CPU 也能运行。

```bash
cd deploy
docker compose -f docker-compose.yml -f docker-compose.infinity.yml up -d
# deploy/.env:
#   AGENT_RERANK_PROVIDER=infinity
#   AGENT_RERANK_BASE_URL=http://infinity:7997
```

- 镜像 `michaelf34/infinity:0.0.80`，容器内监听 7997，不发布宿主机端口。
- 模型缓存：`HF_CACHE_DIR` 指向宿主机 HF cache（HF_HOME，含 `hub/`），bind mount 到
  容器 `/models`；默认 `./hf-cache`。例如已有 `~/.cache/huggingface` 时设置
  `HF_CACHE_DIR=/home/agent/.cache/huggingface`，不需要复制到 Docker 卷。
- CPU 实测 20 个候选约 1.2s；GPU 可设 `INFINITY_DEVICE=cuda` 并取消 overlay 里的
  GPU 资源预留注释。`INFINITY_BATCH_SIZE` 默认 8。
- 同时叠加 `docker-compose.embedding.yml` 时，TEI 的 `rerank` 容器也会启动但不会被
  使用，可执行 `docker compose stop rerank`。

### 全文索引版本与状态

`GET /api/knowledge/status` 除 embedding 配置外，还会 best-effort 返回：

```json
{"lexical_index": {"tokenizer_version": "jieba-v1", "stale_chunks": 0}}
```

- `tokenizer_version` 是当前分词器版本；只有版本一致的切块参与词法腿。
- `stale_chunks` 是 `tokenizer_version` 落后于当前值的切块数。升级分词器版本后旧切块
  自动退出词法检索（向量腿仍可用），**重新上传文档**即可清除 stale 切块。
- 统计失败时 `lexical_index` 标记为不可用，但接口仍返回 embedding 状态，不返回 5xx。

## 模型缓存观测

`GET /api/agents/<name>/chat/<sid>/usage` 汇总每个会话的缓存命中/未命中/写入 token、
命中率与重置原因计数。命中率下降时按以下顺序排查：

1. 看 `cache_reset_reasons`：`compression`、`memory_changed`、`prefix_changed`、
   `model_changed`、`provider_changed` 都会使后续前缀失效，属于预期重置。
2. 确认供应商能力：DeepSeek 与已确认的 OpenAI 兼容模型自动缓存；GLM / 自定义默认
   `unknown`，没有命中不代表应用出错。
3. 检查静默失效源：system prompt 中的时间戳/随机值、工具集合变化、每轮重新种子
   历史、模型或供应商切换。

缓存是 best-effort：供应商可能因 TTL、驱逐或未达最小缓存单元而不命中；缓存指标只
用于观测与用量统计，不驱动业务分支。供应商未上报缓存字段时，运行指标不写入缓存键；
会话聚合中的缓存 token 显示为 0。

## 已知限制

- Tool Bridge 的 MCP 会话池按 uvicorn worker 隔离：`TOOL_BRIDGE_WORKERS=N`（或直接 `--workers N`）时总连接数约为 `N × MCP_POOL_MAX_SESSIONS`，不跨 worker/进程共享；高频调用横向扩容时注意上游连接上限。`MCP_POOL_MAX_SESSIONS=0` 可关闭复用（每次新建连接），用于回滚或排障。
- 用户系统是演示规模：没有登录限流、邮箱验证、找回密码；生产环境令牌必须走 HTTPS。
- 工作区工具（Terminal / FileEditor / Glob / Grep）**默认关闭**，由 `AGENT_WORKSPACE_TOOLS_ENABLED` 与 agent 的 `workspace_tools` 双重控制；chat/resume 也可按配置启用。开启后不再在 agent-runtime 进程内执行，而是由 `sandbox` 服务在按 `(user_id, workspace_id)` 创建/复用的隔离容器内执行：`--network none`（无网络）、只读根文件系统 + tmpfs、非 root、cap-drop、no-new-privileges，并限制 pids/内存/CPU/超时/输出；容器只挂当前工作区目录，不能访问其他工作区或宿主文件系统。仍需注意：`sandbox` 服务挂载 `/var/run/docker.sock`（高权限），且这是单机 Docker 容器隔离，不是 VM/Firecracker 级多租户隔离；生产启用前应完成网络/文件系统/资源隔离的安全验证。关闭时 sandbox 不创建任何工作区容器。
- 工作区文件浏览（列表/上传/下载/删除）不依赖工作区工具开关；开关关闭时 agent 只是没有 Terminal/FileEditor/Glob/Grep，用户仍可在侧栏管理工作区文件。
- `agent_events` / `agent_runs` / `agent_files` 会持续增长，需按 `AGENT_RETENTION_DAYS` 定期运行 `scripts/cleanup_agent_data.py`；清理不会删除仍存在的用户工作区目录。`agent_stearings` 随 `agent_runs` 级联删除，`kb_answer_watches` 随会话/消息级联删除。
- 会话分享链接是持有者能力且明文仅在创建时返回一次；工作区成员权限变化不会自动吊销已创建链接，需由 editor+ 手动撤销或等待过期。搜索使用数据库 `ILIKE`（无全文索引扩展），超大历史量下按标题/内容模糊匹配性能有限；引用编号在单轮多次 `search_knowledge` 合并时按出现顺序重新编号，跳转以最终来源列表为准。
- 会话导出包含当前用户视角的反馈与当前会话事件摘要；导出文本复用 `redact_secrets`，但无法保证识别所有自定义敏感格式，分享/导出前请自行确认内容。
- 技能包里的 `scripts/` 只作为文本资源保存，**不会执行**；技能正文属于用户上传内容，共享技能仅由管理员发布，普通用户只能绑定自己的或已发布的共享技能。
- 聊天消息与简历正文会发送到 DeepSeek 的第三方 API（`https://api.deepseek.com`），由此产生的内容与费用自担；不要在对话里粘贴敏感个人信息，或自行换成内网模型（替换点在 `agent-runtime/agent_runtime/deepseek.py`）。
- 图片仅支持受信任引用：工作区图片用 `![说明](workspace:/相对路径)`、作品图用 `![说明](asset://<id>)`，由前端解析为短期签名 URL；外部图片 URL、data URI、表单、样式等标签仍会被前端移除（DOMPurify FORBID_TAGS），简历正文以纯文本排版展示。简历图片通过预览中的插入点上传并写成 `asset://` 引用，保存后进入 Markdown 正文。
- 知识库检索默认使用混合召回（jieba 词法腿 + pgvector 向量腿 → RRF → 候选配额/去重），可选自托管 TEI 或 Infinity 交叉编码器重排；仍**没有 OCR**、没有外部 BM25/全文引擎（词法腿用 PostgreSQL `ts_rank_cd` + jieba 通用 IDF，领域术语可能不如专用 BM25 词典），也没有查询改写或检索评测集。小库穷举重排默认关闭（阈值 `0`），开启后耗时随切块数增长；重排未配置时不重排（`retrieval.rerank=disabled`），不可达/超时时降级为融合结果（HTTP 200，`rerank=unavailable`），不阻断检索。embedding 仍是硬依赖：不可用时直接检索返回 503，聊天/简历的 `search_knowledge` 会报错并降级为不检索。片段质量取决于切块与 embedding 模型，且只返回 `ready` 文档。
- 聊天/简历的知识库与技能绑定是会话级的：`/skill` 只把技能加入当前会话选择（一次一个），多技能请用多选面板；`/` 只在输入开头解析，未知 `/xxx` 按普通文本发送。
