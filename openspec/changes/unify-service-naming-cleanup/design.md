# Design

## Context

改名分两轮完成：

1. `mcp-demo` → `agent-hub`（品牌、数据库、localStorage 键）；
2. 项目一/二/三/四 → `hub-server` / `tool-bridge` / `agent-runtime` / `web-console`，并新增 `gateway`（目录、Python 包、compose 服务、镜像、卷、环境变量）。

第二轮只扫了运行层（代码、部署、测试、README、`docs/agent-framework.md`），没有扫 OpenSpec 变更记录；`docs/superpowers/` 下的历史计划只被扫了一半。因此现在旧名集中在文档层，且 delta spec 正文中的“项目一/二/三”会在归档时进入正式 specs。

在第一版清理方案之后，用户又确认要把此前视为“稳定标识”的四类运行时标识也统一：JWT issuer / MCP serverInfo、数据库名、localStorage 键、历史验证项目名。动机见 `proposal.md`。

## Goals / Non-Goals

**Goals:**

- 让仓库内所有文档、计划和变更记录使用同一套服务名与路径。
- 让运行时标识也使用服务名：`hub-server`、`hub_server`、`agent_runtime`、`hub_server_auth` 等。
- 消除归档污染：5 个 delta spec 的需求正文不再出现“项目一/二/三”。
- 修正 README 中不可执行的 compose 服务名与注释中的旧简称。

**Non-Goals:**

- 不修改 API 路由、业务逻辑、数据库 schema 或 compose 服务编排结构。
- 不重写历史文档的结论、日期和背景叙述，只替换名称与路径。
- 不重命名真实 git 分支，不改数据库集群用户/密码，不改 Docker 镜像标签与 compose 项目名。
- 不做数据库数据迁移、不做 localStorage 旧键兼容（用户明确选择清空/重新登录）。

## Decisions

### 1. 历史文档回写新名，但真实 git 分支不动

`docs/superpowers/` 下的计划/设计/汇报带日期，通常可视为快照。本次按“全仓库统一”的要求**回写名称与路径**，保留日期和当时的绝对路径（如 `/mnt/d/work/agent-hub`）。

对分支名的处理：

- 文档中的 `feature/agents-frontend` 文字改为 `feature/agents-web-console`。
- 真实本地 git 分支 `feature/agents-frontend` **不重命名**（用户选择“只改文档”）。
- 替代方案：执行 `git branch -m` 并同步远端。放弃，因为这是真实历史分支，且不改代码行为。

### 2. 归档变更同样回写

`openspec/changes/archive/2026-11-27-add-dompurify-forbid-tags-and-suggested-actions/` 的 5 处旧名一并替换。

- 理由：用户要求全仓库零残留；git 历史仍是原始提案的最终来源。
- 约束：只替换名称/路径，不改写归档中的决策与结论。

### 3. 用“定向替换 + 人工复核”，不做全局 sed

`agent` / `server` / `client` 在项目里既是服务名，也是普通英文词和 MCP 概念（MCP 服务端/客户端、agent 框架、agent 循环）。全局替换会破坏语义。

策略：

- **路径**（`frontend/`、`mcp-server/`、`mcp_server/`、`agent/agent/`、`agent/Dockerfile`）总是替换。
- **服务名位置**（架构图 `agent :8003`、启动顺序 `` `server` / `client` / `agent` ``、`（agent，8003）`）替换。
- **普通语义**（“agent 框架”“MCP 客户端/服务端”“agent 循环”）保持不变。
- 每个文件替换后人工复核 diff，禁止对 `*.md` 做无差别 sed。

### 4. 映射表

| 旧称呼 | 新称呼 | 说明 |
|---|---|---|
| 项目一 / `mcp-server` / `mcp_server` | Hub Server / `hub-server` / `hub_server` | 含 `mcp-server/mcp_server/...` 路径 |
| 项目二 / `mcp-client` / `mcp_client` | Tool Bridge / `tool-bridge` / `tool_bridge` | REST 工具代理 |
| 项目三 / `agent/agent` | Agent Runtime / `agent-runtime` / `agent_runtime` | 自研 agent 运行时 |
| 项目四 / `frontend/` | Web Console / `web-console` | Vue 3 前端 |
| compose 服务 `web` | `gateway` | 网关提取变更中的旧服务名 |
| `UPSTREAM_SERVER` / `UPSTREAM_AGENT` | `UPSTREAM_HUB_SERVER` / `UPSTREAM_AGENT_RUNTIME` | 与现实现对齐 |
| `agent-hub-hub-server` | `hub-server` | JWT issuer + MCP `serverInfo.name` |
| `agent_hub_hub_server` | `hub_server` | Hub Server 数据库名 |
| `agent_hub_agent_runtime` | `agent_runtime` | Agent Runtime 数据库名 |
| `agent_hub_auth` | `hub_server_auth` | 登录态 localStorage 键 |
| `agent_hub_chat_session` / `agent_hub_resume_session` / `agent_hub_agent_name` / `agent_hub_agent_session_*` | `agent_runtime_*` | 会话与 agent 选择键 |
| `mcpdemo-verify` | `agent-hub-verify` | 历史验证用 compose 项目名 |
| `feature/agents-frontend`（文档文字） | `feature/agents-web-console` | 真实 git 分支不重命名 |

### 5. 运行时标识的兼容策略

- **JWT issuer / MCP serverInfo**：直接改为 `hub-server`。接受旧令牌失效；README 增加“升级后需重新登录”的说明。MCP 客户端若缓存了 serverInfo 名称，重连即可。
- **数据库名**：直接改为 `hub_server` / `agent_runtime`。用户选择清空开发数据，因此不写迁移脚本；通过 `docker compose down -v` 删除 `agent-hub_db-data` 后按新名重建，`deploy/.env` 中的 `POSTGRES_DB` 同步改为 `hub_server`。
- **localStorage**：直接换新键，不写旧键回退。用户重新登录，未结束会话不再恢复；在 README / web-console README 中注明这一行为变化。
- **数据库用户 / 密码**：保持 `agent_hub` / `agent_hub_dev`，避免扩大为集群级凭证迁移。

### 6. 稳定标识允许清单（本次仍不改）

- `agent_hub` / `agent_hub_dev`：PostgreSQL 集群用户与密码。
- `~/.agent_hub_tool_bridge_credentials.json` 及对旧凭证文件的回退逻辑：CLI 本地凭证文件。
- `agent-hub-hub-server:local` 等 Docker 镜像标签、compose 项目名 `agent-hub`、命名卷 `agent-runtime-workspaces`：部署标识，不属于本次服务名统一范围。
- `/mnt/d/work/agent-hub`：历史文档中的真实绝对路径。

### 7. 不产生 spec 变更

这是一次命名与配置清理，没有新增或改变用户可见能力。按 OpenSpec 约定在 `.openspec.yaml` 设 `skip_specs: true`，不新增或修改正式能力。

## Risks / Trade-offs

- [误替换普通词 `agent` / `server` / `client`] → 只替换路径和服务名位置；逐文件审 diff。
- [旧令牌失效] → 已接受；README 明确提示重新登录。
- [开发数据丢失] → 已接受；执行 `docker compose down -v` 前在提交说明中注明，仅影响 `agent-hub` 项目卷。
- [用户掉登录 / 丢会话] → 已接受；localStorage 直接换新键，不做兼容回退。
- [历史文档失真] → 只改名称与路径，保留日期和结论；原始版本留在 git 历史。
- [漏扫或新产生旧名] → 用 Unicode-aware 的 `rg` 全仓验证；不要用 `git grep '项目[一二三]'`（C locale 下方括号按字节匹配，会漏报/误报）。验证结果只允许出现允许清单。
- [误改集群凭证或镜像标签] → 验证阶段单独核对 `agent_hub` 用户、镜像标签、compose 项目名未变化。

## Migration Plan

1. 改 delta spec（归档前置风险最高）。
2. 改活跃变更的 proposal/design/tasks，修正 gateway 变更中的旧环境变量名。
3. 改历史文档、归档变更、README 与代码注释。
4. 改运行时标识：issuer/serverInfo、数据库名与默认连接串、compose/init/env、localStorage 键及测试。
5. 更新 `deploy/.env` 的 `POSTGRES_DB=hub_server`，执行 `docker compose down -v` 删除开发数据卷，再 `docker compose up -d --build`。
6. 跑定向测试与前端构建；验证通过后一次提交。需要回滚时 revert 该提交并恢复旧数据卷（数据不可恢复，需重新初始化）。

向量库 / embedding 冒烟**不在本机执行**：用户说明向量库此前在 `walker@172.20.10.6` 上测试，当前机器跑不了。本次本地只验证 `db`、`hub-server`、`agent-runtime`、代码测试与前端构建；知识库/embedding 相关验收作为远程 follow-up，凭据不写入仓库或变更文档。

## Open Questions

（无。）
