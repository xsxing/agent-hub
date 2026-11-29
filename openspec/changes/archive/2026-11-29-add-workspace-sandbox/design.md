# Design

## Context

- `agent-runtime/agent_runtime/framework/workspace.py` 的 `WorkspaceToolSource` 直接处理 `terminal` / `file_editor` / `glob` / `grep`：Terminal 用 `subprocess.Popen(["/bin/bash","-lc",command])` 在 agent-runtime 容器内执行；文件工具在进程内读写 `AGENT_WORKSPACE_ROOT/<user_id>/<session_id>`。
- 现有隔离只有路径检查、环境变量白名单、`resource.setrlimit`、超时与输出截断；没有文件系统命名空间和网络隔离。
- `Workspace` 负责创建/校验 `<user_id>/<session_id>` 目录，命名卷 `agent-hub_agent-runtime-workspaces` 挂到 `/data/workspaces`。
- 远端 Docker 29.10.1；`volume-subpath` 可用（要求卷内子目录已存在）。
- compose 中 agent-runtime 运行非 root `demo`，未挂 Docker socket；gateway 是唯一入口。

## Goals / Non-Goals

**Goals:**

- 四个工作区工具都在会话专属容器中执行。
- 文件系统、网络、资源、生命周期隔离可验证。
- 保持工具参数、结果形状与错误语义不变。
- Docker socket 只暴露给专用 sandbox 服务，agent-runtime 不持有。

**Non-Goals:**

- 不做多租户 Kubernetes/Firecracker 级隔离；本次是单机 Docker 容器沙箱。
- 不让 sandbox 访问互联网或 compose 内部服务。
- 不改变 LLM、知识库、技能、数据库或用户系统。
- 不为 sandbox 提供宿主机端口或公共 API。
- 不做跨主机调度；sandbox 与 agent-runtime 在同一 Docker 主机。

## Decisions

### 1. 独立 sandbox 服务 + 每会话容器

新增 `sandbox/` 服务（Python + Docker SDK）与 `agent-hub-sandbox` 镜像：

- compose 服务 `sandbox` 只挂 `/var/run/docker.sock` 和工作区卷的只读元数据（不需要直接挂卷）；不发布端口。
- `agent-runtime` 通过 `http://sandbox:8000` 调用内部 API；不挂 Docker socket。
- 每个 `(user_id, session_id)` 一个容器，labels：`agent-hub.sandbox=1`、`session_id`、`user_id`；按会话复用。

- 理由：把高权限 Docker API 集中到一个受控服务；业务进程被攻破也不能直接控制 Docker。
- 替代方案：agent-runtime 直挂 Docker socket。放弃，风险过大。
- 替代方案：进程内 bubblewrap/nsjail。放弃，隔离强度与可运维性弱于容器，且用户选择容器方案。

### 2. sandbox 内部 API

`POST /v1/tools/<tool>`：

```
{
  "user_id": 1,
  "session_id": "uuid",
  "arguments": { ... 与现有工具一致 ... }
}
→ { "ok": true, "text": "...", "data": {...} } 或 { "ok": false, "text": "..." }
```

- 使用 `X-Sandbox-Token` 内部服务令牌；只监听 compose 网络，不发布宿主机端口。
- 校验 `user_id`/`session_id` 为预期格式；只允许四个工具名；拒绝其他镜像/命令/挂载参数。
- 工具名与参数直接映射现有 schema；错误文本保持可读、无宿主机内部细节。
- 服务端不记录完整命令/文件内容；日志只记 tool/session/耗时/错误类型。

### 3. 容器规格

固定镜像 `agent-hub-sandbox:local`（Debian slim + bash/coreutils/grep/find/python3 + `workspace_ops.py`）：

```
--network none
--read-only
--tmpfs /tmp:rw,noexec,nosuid,size=64m
--user 1000:1000
--cap-drop ALL
--security-opt no-new-privileges
--pids-limit <config>
--memory <config>
--cpus <config>
--mount type=volume,source=<workspace-volume>,target=/workspace,volume-subpath=<user_id>/<session_id>
--workdir /workspace
--label agent-hub.sandbox=1,session_id=...,user_id=...
```

- 不挂 Docker socket、宿主目录、其他会话目录；不 privileged；不加额外 capabilities。
- `volume-subpath` 要求子目录已存在：agent-runtime 在调用前用现有 `Workspace.ensure()` 创建；sandbox 服务在创建容器前检查卷内路径（Docker volume inspect / 短生命周期 helper），缺失则返回错误。
- 若 Docker 不支持 `volume-subpath`（旧版本），回退为从 Docker volume `Mountpoint` 绑定 `<user>/<session>` 子目录；仍然只挂该会话。
- 资源上限可配置，默认 memory 256MB、cpus 1、pids 128、terminal timeout 30s。

### 4. 工具执行

- `terminal`：`docker exec <container> /bin/bash -lc <command>`；stdout/stderr 分离、超时杀进程组、输出截断。
- `file_editor` / `glob` / `grep`：`docker exec` 在容器内运行 `python3 /opt/sandbox/workspace_ops.py <tool>`，通过 stdin 传 JSON；helper 在 `/workspace` 内做路径校验、配额、读改写/遍历/正则搜索，返回 JSON。
- 所有执行都带超时；超时通过 Docker exec 的进程终止 + 容器内进程组清理；输出上限与现有设置一致。
- 为什么用容器内 helper 而不是 sandbox 服务直接读写卷：helper 在隔离命名空间内执行，文件操作与 terminal 共享同一沙箱边界；服务不直接碰工作区内容。

### 5. 生命周期与清理

- 首次工具调用创建容器；后续复用；空闲超过 `AGENT_WORKSPACE_SANDBOX_IDLE_SECONDS`（默认 900）回收。
- 最大容器数 `AGENT_WORKSPACE_SANDBOX_MAX_CONTAINERS`（默认 20）；超过时回收最久未使用容器。
- 会话删除/保留期清理：`agent-hub.sandbox=1` + `session_id` labels 的容器在清理脚本/后台循环中移除。
- 进程退出不删除容器（会话可恢复）；清理由 sandbox 服务周期任务与 `scripts/cleanup_agent_data.py` 协作。

### 6. Agent Runtime 集成

- `WorkspaceToolSource` 改为 facade：
  - `AGENT_WORKSPACE_TOOLS_ENABLED=false` → 不注册工具（现状）。
  - 启用且配置 `AGENT_WORKSPACE_SANDBOX_URL` → 使用 `SandboxHttpToolSource`，把 tool name/arguments/session/user 发给 sandbox。
  - 启用但未配置 sandbox → 启动失败（fail fast），不注册进程内实现。
- `Workspace` 仍负责创建/校验/清理会话目录；工具执行不再调用本地 handlers。
- 现有 `Observation(ok, text, data)` 形状不变；错误统一为 `ok=false`。
- 测试可注入 `SandboxClient` 假实现；真实沙箱用 Docker 集成测试。

### 7. 安全与可观测

- sandbox API 仅 compose 网络可达；服务令牌从 compose secret/env 注入；轮换不进入日志。
- 容器固定镜像、固定参数；禁止从请求传入镜像、挂载、网络、capabilities、privileged。
- 容器无网络；无 host 挂载；只读根；非 root；cap-drop；no-new-privileges；pids/memory/cpu 限制。
- 日志记录 session/tool/duration/exit code/错误类型；默认不记录命令文本、文件内容、stdout/stderr 原文。
- 容器 labels 用于审计与清理；拒绝重复/非法 labels。

## Risks / Trade-offs

- [Docker socket 是高权限接口] → 只给 sandbox 服务；固定镜像/参数；不发布端口；服务令牌；审计 labels。
- [容器逃逸/内核漏洞] → cap-drop、非 root、只读根、无网络、no-new-privileges、资源限制；仍非虚拟机级隔离，文档说明。
- [volume-subpath 兼容性] → 启动时探测；旧 Docker 回退到 volume Mountpoint 的子目录 bind；任务中验证。
- [每会话容器开销/启动延迟] → 懒创建并复用；空闲回收；上限；首次工具调用接受额外延迟。
- [容器泄漏] → 周期清理 + labels + 会话保留期清理；测试覆盖。
- [无网络导致命令失败] → 明确限制；需要网络的命令应走 Tool Bridge/MCP 工具，而不是 Terminal。
- [workspace 权限不一致] → 卷内目录由 agent-runtime 以 uid 1000 创建，sandbox 以 1000 运行；集成测试验证读写。
- [sandbox 单点故障] → 工具返回错误，聊天/知识库/技能继续；健康检查与 restart 策略。
- [测试依赖 Docker] → 单元用假 Docker/Sandbox 客户端；集成测试标记为 Docker/远端。

## Migration Plan

- 默认 `AGENT_WORKSPACE_TOOLS_ENABLED=false`，现有部署行为不变。
- 开启时部署 `sandbox` 服务与镜像，设置 `AGENT_WORKSPACE_SANDBOX_URL`/token；重建 agent-runtime。
- 无数据库迁移；workspace 卷保留。
- 回滚：关闭工作区工具或回退到上一提交；不静默回退进程内执行。

## Open Questions

（无。）
