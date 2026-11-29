# Tasks

## 1. 基线与验证口径

- [x] 1.1 记录清理前基线：`rg -o 'mcp-server|mcp_server|mcp-client|mcp_client|frontend|项目一|项目二|项目三|agent-hub-hub-server|agent_hub_hub_server|agent_hub_agent_runtime|agent_hub_auth|mcpdemo-verify' openspec/changes docs README.md gateway web-console agent-runtime hub-server tool-bridge .dockerignore deploy | wc -l`，验证输出与 proposal 中的“约 170 处”加运行时标识后一致（允许 ±15），并保存到提交说明。
- [x] 1.2 固定 Unicode-aware 验证命令：使用 `rg`（不要用 `git grep '项目[一二三]'`，C locale 下方括号按字节匹配会产生漏报/误报），并在扫描时排除本变更目录 `openspec/changes/unify-service-naming-cleanup/**`（该目录本身记录旧名）。

## 2. Delta spec 需求正文（归档前置，最高优先级）

- [x] 2.1 `openspec/changes/add-user-management-and-model-config/specs/user-management/spec.md`：正文“项目一”改为 `Hub Server`（第 7、31 行），不改 SHALL/MUST 结构；验证 `rg '项目[一二三]'` 该文件无输出。
- [x] 2.2 `openspec/changes/add-user-management-and-model-config/specs/model-configuration/spec.md`：正文“项目一”改为 `Hub Server`；验证 `rg '项目[一二三]'` 该文件无输出。
- [x] 2.3 `openspec/changes/add-self-built-agent-framework/specs/agent-runtime/spec.md`：第 47、49、62 行“项目一/项目二”分别改为 `Hub Server` / `Tool Bridge`；验证 `rg '项目[一二三]'` 该文件无输出。
- [x] 2.4 `openspec/changes/add-self-built-agent-framework/specs/agent-orchestration/spec.md`：第 35 行“项目一”改为 `Hub Server`；验证同上。
- [x] 2.5 `openspec/changes/add-self-built-agent-framework/specs/agent-llm-gateway/spec.md`：第 38 行“项目二或项目一”改为 `Tool Bridge` / `Hub Server`；验证同上。
- [x] 2.6 复核全部 delta spec：`rg '项目[一二三]' openspec/changes/*/specs` 无输出，且 `git diff --stat` 只涉及上述 5 个 spec 文件。

## 3. 活跃变更的 proposal / design / tasks

- [x] 3.1 `extract-gateway-service`：`frontend/` → `web-console/`，compose 服务 `web` → `gateway`（仅服务名语境），`UPSTREAM_SERVER` / `UPSTREAM_AGENT` → `UPSTREAM_HUB_SERVER` / `UPSTREAM_AGENT_RUNTIME`；验证 `rg 'frontend/|UPSTREAM_SERVER|UPSTREAM_AGENT\b' openspec/changes/extract-gateway-service` 无输出，且 `rg 'web-console/|UPSTREAM_HUB_SERVER'` 能命中。
- [x] 3.2 `add-user-management-and-model-config`：`mcp-server/mcp_server/` → `hub-server/hub_server/`，`agent/agent/` → `agent-runtime/agent_runtime/`，`frontend/` → `web-console/`，剩余“项目一/二/三”改服务名；验证 `rg 'mcp-server|mcp_server|frontend/|项目[一二三]' openspec/changes/add-user-management-and-model-config` 无输出。
- [x] 3.3 `add-self-built-agent-framework`：`项目一/二/三` 改为 `Hub Server` / `Tool Bridge` / `Agent Runtime`，`agent/` 路径改 `agent-runtime/agent_runtime/`；验证 `rg '项目[一二三]|mcp-server|mcp_server|frontend/' openspec/changes/add-self-built-agent-framework` 无输出。
- [x] 3.4 `add-model-provider-presets`：`mcp-server/mcp_server/` → `hub-server/hub_server/`，`frontend/README.md` → `web-console/README.md`；验证 `rg 'mcp-server|mcp_server|frontend/' openspec/changes/add-model-provider-presets` 无输出。
- [x] 3.5 `add-kb-multi-format-ingestion`：`frontend/nginx/` → `gateway/nginx/`，`agent/Dockerfile` → `agent-runtime/Dockerfile`，`agent/agent/knowledge/` → `agent-runtime/agent_runtime/knowledge/`，`agent/pyproject.toml` / `agent/requirements.txt` 同理；验证 `rg 'frontend/|agent/agent|agent/Dockerfile' openspec/changes/add-kb-multi-format-ingestion` 无输出。
- [x] 3.6 `add-kb-task-management`：剩余的 `agent/agent/` 等旧路径改为 `agent-runtime/agent_runtime/`；验证 `rg 'agent/agent|mcp-server|frontend/' openspec/changes/add-kb-task-management` 无输出。
- [x] 3.7 复核活跃变更：`rg 'mcp-server|mcp_server|mcp-client|mcp_client|frontend|项目[一二三]' openspec/changes --glob '!archive/**'` 无输出。

## 4. 历史文档（docs/superpowers）

- [x] 4.1 `docs/superpowers/plans/2026-11-26-agents-frontend.md`：第 532 行布局列表改为 `hub-server / tool-bridge / agent-runtime / web-console / deploy / tests`；第 562、579、616 行 `cd frontend` 改为 `cd web-console`；第 553 行 localStorage 键 `agent_hub_auth` 改为 `hub_server_auth`；验证 `rg 'cd frontend|agent / frontend|agent_hub_auth' docs/superpowers` 无输出。
- [x] 4.2 `docs/superpowers/specs/2026-11-26-agents-frontend-design.md`：第 5 行 `agent / frontend` 改为 `agent-runtime / web-console`；第 120 行包目录 `agent-runtime/` 改为 `agent_runtime/`；第 127、206、210、219、238 行数据库名按映射表更新；验证 `rg 'agent / frontend|agent_hub_hub_server|agent_hub_agent_runtime' docs/superpowers` 无输出，且该文件目录树中包名与 `agent-runtime/agent_runtime/` 一致。
- [x] 4.3 `docs/superpowers/2026-11-27-完成汇报.md`：第 5 行分支文字 `feature/agents-frontend` 改为 `feature/agents-web-console`；第 37 行 `mcpdemo-verify` 改为 `agent-hub-verify`；验证 `rg 'feature/agents-frontend|mcpdemo-verify' docs/superpowers` 无输出，并确认 `git branch --list feature/agents-frontend` 仍存在（真实分支未重命名）。

## 5. 归档变更

- [x] 5.1 归档变更命名同步：`archive/2026-11-27-add-dompurify-forbid-tags-and-suggested-actions/` 的 `frontend/` → `web-console/`、`agent/agent/` → `agent-runtime/agent_runtime/`；`archive/2026-11-27-harden-agent-runtime/` 的 `agent/agent/`、`agent/pyproject.toml`、`agent/requirements.txt`、`agent/Dockerfile`、`agent.wsgi:app` 同步新名；只改名称/路径，不改决策与结论。验证 `rg 'frontend/|agent/agent|agent/Dockerfile|agent/pyproject|agent/requirements' openspec/changes/archive` 无输出。

## 6. README 与代码注释

- [x] 6.1 `README.md` 架构图（第 25-29、49、57 行）：`server :8001` → `hub-server :8001`，`client :8002` → `tool-bridge :8002`，`agent :8003` → `agent-runtime :8003`；验证 `rg 'server :8001|client :8002|agent :8003' README.md` 无输出，并目测 ASCII 图列宽仍对齐。
- [x] 6.2 `README.md` 第 201 行启动顺序：`` `server` / `client` / `agent` `` 改为 `` `hub-server` / `tool-bridge` / `agent-runtime` ``；验证这些名称与 `deploy/docker-compose.yml` 的服务键逐一对应（`rg '^  [a-z][a-z-]*:$' deploy/docker-compose.yml`）。
- [x] 6.3 `README.md` 第 516 行接口说明：`Agent Runtime（agent，...）` 改为 `Agent Runtime（agent-runtime，...）`；验证 `rg 'Agent Runtime（agent，' README.md` 无输出。
- [x] 6.4 `gateway/nginx/default.conf.template` 第 7 行注释：`（Agent Runtime，agent，...）` 改为 `（Agent Runtime / agent-runtime，...）`；验证该行不再出现孤立的 `agent` 简称，且 `${UPSTREAM_HUB_SERVER}` / `${UPSTREAM_AGENT_RUNTIME}` 占位仍存在（`rg 'UPSTREAM_' gateway/nginx/default.conf.template`）。
- [x] 6.5 `web-console/vite.config.js` 第 7 行注释：`Agent Runtime（agent，8003）` 改为 `Agent Runtime（agent-runtime，8003）`；验证 `rg '（agent，' web-console/vite.config.js` 无输出，且 `npm run build` 仍通过。
- [x] 6.6 `agent-runtime/Dockerfile` 第 1 行、`agent-runtime/agent_runtime/alembic.ini` 第 1 行、`agent-runtime/agent_runtime/alembic/env.py` 第 1 行：`Agent Runtime（agent）` 改为 `Agent Runtime（agent-runtime）`；验证 `rg 'Agent Runtime（agent）' agent-runtime` 无输出，且 `python -m alembic -c agent-runtime/agent_runtime/alembic.ini heads` 可正常读取配置。
- [x] 6.7 `.dockerignore` 第 1 行注释：`（gateway/agent/server/client）` 改为 `（gateway / hub-server / tool-bridge / agent-runtime）`；验证 `rg 'gateway/agent/server/client' .dockerignore` 无输出。

## 7. 运行时标识统一

- [x] 7.1 JWT issuer / MCP serverInfo：`hub-server/hub_server/auth.py:23` 的 `ISSUER` 与 `hub-server/hub_server/mcp_endpoint.py:43` 的 `serverInfo.name` 改为 `hub-server`；验证 `rg 'agent-hub-hub-server' hub-server` 只剩 Dockerfile 的镜像标签说明（或为零），且 `rg 'ISSUER = "hub-server"|"name": "hub-server"' hub-server` 命中。
- [x] 7.2 测试期望：`tests/test_mcp_endpoint.py:27` 的 serverInfo 断言改为 `hub-server`；验证 `uv run pytest -q tests/test_mcp_endpoint.py tests/test_auth.py` 通过。
- [x] 7.3 `README.md:18` 的稳定标识说明改为：JWT issuer / MCP `serverInfo.name` 统一为 `hub-server`，升级后旧令牌失效、需重新登录；验证该行不再出现 `agent-hub-hub-server`。
- [x] 7.4 数据库默认连接串：`hub-server/hub_server/app.py:18`、`hub-server/hub_server/alembic/env.py:24`、`agent-runtime/agent_runtime/app.py:61`、`agent-runtime/agent_runtime/alembic/env.py:33`、`scripts/cleanup_agent_data.py:30` 中的库名分别改为 `hub_server` / `agent_runtime`（用户仍为 `agent_hub`）；验证 `rg 'agent_hub_hub_server|agent_hub_agent_runtime' hub-server agent-runtime scripts` 无输出。
- [x] 7.5 部署配置：`deploy/docker-compose.yml` 的 `POSTGRES_DB`、`pg_isready`、两个 `HUB_SERVER_DATABASE_URL`、三处 `AGENT_RUNTIME_DATABASE_URL` 与注释改为新库名；`deploy/.env.example:6,10` 与 `deploy/postgres/init/01-create-agent-runtime-db.sql:2` 同步；`deploy/.env`（本地、不入库）的 `POSTGRES_DB` 改为 `hub_server`；验证 `rg 'agent_hub_hub_server|agent_hub_agent_runtime' deploy` 无输出（排除 `.env` 中不可读内容），且 `grep '^POSTGRES_DB=hub_server' deploy/.env` 命中。
- [x] 7.6 文档数据库名：`README.md`（第 60、61、230、280、281、559、560、571、576、732、745、820 行）、`docs/agent-framework.md:371`、`docs/superpowers/plans/2026-11-26-agents-frontend.md:19,63,68`、`docs/superpowers/specs/2026-11-26-agents-frontend-design.md:127,206,210,219,238` 按映射表更新；验证 `rg 'agent_hub_hub_server|agent_hub_agent_runtime' README.md docs` 无输出。
- [x] 7.7 localStorage 键（代码）：`web-console/src/stores/auth.js:4,6`、`web-console/src/main.js:35`、`web-console/src/views/ChatView.vue:3,15`、`web-console/src/views/ResumeView.vue:6,26`、`web-console/src/views/AgentView.vue:3,17`、`web-console/src/components/AgentChat.vue:38`、`web-console/src/App.vue:24`、`web-console/src/composables/useConversation.js:3` 改为 `hub_server_auth` / `agent_runtime_chat_session` / `agent_runtime_resume_session` / `agent_runtime_agent_name` / `agent_runtime_agent_session_*`；验证 `rg 'agent_hub_auth|agent_hub_chat_session|agent_hub_resume_session|agent_hub_agent_name|agent_hub_agent_session' web-console/src` 无输出，且 `npm run build` 通过。
- [x] 7.8 localStorage 键（文档）：`web-console/README.md:70,75,135,138,164` 改为新键，并注明“升级后需重新登录、未结束会话不再恢复”；验证 `rg 'agent_hub_auth|agent_hub_chat_session|agent_hub_resume_session' web-console/README.md` 无输出。
- [x] 7.9 清空开发数据库：确认 `deploy/.env` 的 `POSTGRES_DB=hub_server` 后，执行 `docker compose -f deploy/docker-compose.yml down -v` 删除 `agent-hub_db-data`，再执行 `docker compose -f deploy/docker-compose.yml up -d --build`；验证 `docker compose -f deploy/docker-compose.yml ps` 中 `db`、`hub-server`、`agent-runtime` 为 healthy，且 `docker compose -f deploy/docker-compose.yml exec -T db psql -U agent_hub -d postgres -c '\l'` 能看到 `hub_server` 与 `agent_runtime`，看不到 `agent_hub_hub_server` / `agent_hub_agent_runtime`。本机不启动 `docker-compose.embedding.yml`，向量/embedding 冒烟留给远程 follow-up。

## 8. 集成验证

- [x] 8.1 全仓旧名扫描：`rg 'mcp-server|mcp_server|mcp-client|mcp_client|frontend|项目一|项目二|项目三|agent-hub-hub-server|agent_hub_hub_server|agent_hub_agent_runtime|agent_hub_auth|mcpdemo-verify' --glob '!uv.lock' --glob '!package-lock.json' --glob '!openspec/changes/unify-service-naming-cleanup/**' .` 的输出只剩允许清单（`agent_hub` 用户/密码、CLI 凭证文件、镜像标签、compose 项目名、历史绝对路径、历史文档文件名 `2026-11-26-agents-frontend*`）或零输出；逐条解释剩余命中。
- [x] 8.2 `openspec validate unify-service-naming-cleanup --strict` 通过；`openspec status --change unify-service-naming-cleanup` 显示 proposal/design/tasks 均 done、specs skipped。
- [x] 8.3 `git diff --check` 无空白错误；`git diff -U0` 复核所有 `.js` / `.vue` 改动只涉及 localStorage 键与注释，`.py` 只涉及默认连接串/issuer/serverInfo，`.yml` 只涉及库名。
- [x] 8.4 稳定标识核对：`rg 'agent_hub|agent_hub_dev' deploy/docker-compose.yml deploy/.env.example tests/conftest.py` 仍能命中数据库用户/密码；Docker 镜像标签 `agent-hub-hub-server:local` 等未变；CLI 凭证文件测试 `uv run pytest -q tests/test_tool_bridge_credentials.py` 通过。
- [x] 8.5 回归：`uv run pytest -q tests/test_mcp_endpoint.py tests/test_auth.py tests/test_agent_db_wiring.py` 通过；`cd web-console && npm run build` 通过。
- [x] 8.6 部署冒烟：`docker compose -f deploy/docker-compose.yml ps` 全部 healthy；`curl -s http://127.0.0.1:8080/ | head` 返回 HTML；`docker compose -f deploy/docker-compose.yml exec -T hub-server python -c "from hub_server.auth import ISSUER; print(ISSUER)"` 输出 `hub-server`。不启动 embedding；知识库/向量链路不在本机验收。

## Workflow follow-up

- 清理完成并通过 review 后，归档 `unify-service-naming-cleanup`。
- 先在任务组 2 完成后，再考虑归档那 6 个已完成的历史变更，避免旧术语进入正式 `openspec/specs/`。
- 开发数据卷已按用户决定清空；如需保留旧数据，只能在执行任务 7.9 前另行备份。
- 向量库 / embedding 冒烟在 `walker@172.20.10.6` 上执行（当前机器跑不了）；凭据不写入仓库、变更文档或提交信息。
