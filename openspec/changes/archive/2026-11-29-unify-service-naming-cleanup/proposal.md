# Proposal

## Why

运行层已经完成 `mcp-demo` → `agent-hub`、项目一/二/三/四 → `hub-server` / `tool-bridge` / `agent-runtime` / `web-console` 的改名，但 OpenSpec 变更记录、历史计划文档和少量 README/注释仍使用旧项目编号、旧目录名与旧服务简称（约 170 处）。此外，用户决定把此前列为“稳定标识”的四类运行时标识也统一到服务名：JWT issuer / MCP serverInfo、数据库名、localStorage 键、历史验证项目名。

最实际的风险有两个：5 个未归档 delta spec 的 MUST/SHALL 正文仍写“项目一/二/三”，一旦归档旧术语会进入正式 `openspec/specs/`；README 的启动顺序仍写 `server` / `client` / `agent` 这些 compose 中不存在的服务名，会误导运维命令。

## What Changes

- **文档旧名清理（原有范围）**：
  - 6 个活跃 OpenSpec 变更的 proposal / design / tasks：旧路径（`mcp-server/mcp_server/...`、`frontend/...`、`agent/...`）、旧服务名（`web` / `server` / `client` / `agent`）和“项目一/二/三”统一为新名；修正 `extract-gateway-service` 中与实现不符的 `UPSTREAM_SERVER` / `UPSTREAM_AGENT`。
  - 5 个 delta spec 的需求正文：`项目一/二/三` → `Hub Server` / `Tool Bridge` / `Agent Runtime`，不改变 SHALL/MUST 结构和语义。
  - `docs/superpowers/**` 历史文档、归档变更、README 架构图与注释同步回写。
- **运行时标识统一（新增，按用户决定）**：
  - JWT `issuer` 与 MCP `serverInfo.name`：`agent-hub-hub-server` → `hub-server`。**BREAKING**：升级后旧访问令牌 / 刷新令牌全部失效，用户需重新登录。
  - 数据库名：`agent_hub_hub_server` → `hub_server`，`agent_hub_agent_runtime` → `agent_runtime`。按用户决定**清空开发数据卷**重建，不提供数据迁移脚本。
  - localStorage 键：`agent_hub_auth` → `hub_server_auth`；`agent_hub_chat_session` / `agent_hub_resume_session` / `agent_hub_agent_name` / `agent_hub_agent_session_<name>` → `agent_runtime_*`。**BREAKING**：不做旧键回退，用户重新登录、未结束会话不再恢复。
  - 历史文档值：`mcpdemo-verify` → `agent-hub-verify`；分支文字 `feature/agents-frontend` → `feature/agents-web-console`（真实本地 git 分支不重命名）。
- **不改**：数据库用户 / 密码 `agent_hub` / `agent_hub_dev`（集群级凭证）、CLI 凭证文件 `~/.agent_hub_tool_bridge_credentials.json` 及其兼容回退、Docker 镜像标签 `agent-hub-*`、compose 项目名 `agent-hub`、历史绝对路径 `/mnt/d/work/agent-hub`。

## Capabilities

### New Capabilities

（无。这是命名与配置清理，没有新增或修改 spec 级能力；变更的 `.openspec.yaml` 设置 `skip_specs: true`。）

### Modified Capabilities

（无。）

## Impact

- 文档：README、`docs/superpowers/**`、`openspec/changes/**`（含 `archive/`）、`gateway/nginx/default.conf.template`、`web-console/vite.config.js`、`agent-runtime/Dockerfile`、`agent-runtime/agent_runtime/alembic.ini`、`agent-runtime/agent_runtime/alembic/env.py`、`.dockerignore`。
- 代码/配置：`hub-server/hub_server/auth.py`、`hub-server/hub_server/mcp_endpoint.py`、`hub-server/hub_server/app.py`、`hub-server/hub_server/alembic/env.py`、`agent-runtime/agent_runtime/app.py`、`agent-runtime/agent_runtime/alembic/env.py`、`scripts/cleanup_agent_data.py`、`deploy/docker-compose.yml`、`deploy/.env.example`、`deploy/postgres/init/01-create-agent-runtime-db.sql`、`web-console/src/**` 的 localStorage 键、相关测试。
- 数据：开发环境删除 `agent-hub_db-data` 卷并按新库名重建；本地用户、会话、技能、知识库数据清空。
- 验证：`rg` 旧名模式只剩允许清单；`openspec validate` 通过；定向测试与前端构建通过；compose 用新库名健康启动。
