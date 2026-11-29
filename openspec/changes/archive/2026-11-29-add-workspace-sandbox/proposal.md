# Proposal

## Why

工作区工具（Terminal / FileEditor / Glob / Grep）目前在 agent-runtime 进程内执行：Terminal 用本地 `subprocess` 跑 bash，只做 cwd、环境变量白名单和资源限制，无法阻止命令访问工作区外文件系统，也没有网络隔离。README「已知限制」第 4 条要求生产环境改用容器沙箱。

## What Changes

- 新增独立 `sandbox` 服务（只有它挂 Docker socket）和 `agent-hub-sandbox` 镜像，按会话创建隔离容器：
  - `--network none`（无网络）
  - 非 root、`--read-only` 根文件系统、`--tmpfs /tmp`
  - `--cap-drop ALL`、`no-new-privileges`
  - CPU / 内存 / pids / 时间限制
  - 只挂载该会话的 workspace 子目录（`volume-subpath=<user>/<session>`）
- Agent Runtime 的四个工作区工具改为通过 sandbox 内部 API 执行；启用工作区工具时必须配置 sandbox，禁止静默回退到进程内执行。
- sandbox 服务提供内部工具 API（terminal / file_editor / glob / grep），校验会话与用户归属、路径、配额、超时和输出上限；沿用现有工具参数与返回形状。
- 容器生命周期：首次使用时创建，按空闲超时/上限回收，会话删除或保留期清理时移除；labels 标记用户/会话。
- 部署：新增 `sandbox` compose 服务，挂载 Docker socket 与 `agent-runtime-workspaces` 卷；不向宿主机发布端口；使用内部服务 token。
- 默认 `AGENT_WORKSPACE_TOOLS_ENABLED=false` 不变；开启后不再使用进程内 Terminal/FileEditor。

## Capabilities

### New Capabilities

- `workspace-sandbox`: 定义工作区工具的容器执行、文件系统与网络隔离、资源限制、生命周期、失败降级和服务端安全边界。

### Modified Capabilities

（无。现有工作区工具行为没有正式 spec；不修改 `openspec/specs/` 下已有规范。）

## Impact

- 新增：`sandbox/` 服务与镜像、sandbox 内部 API、容器编排/清理逻辑、compose 服务与卷挂载。
- 修改：`agent-runtime/agent_runtime/framework/workspace.py`（工具源改为 sandbox 客户端）、`framework/config.py`（sandbox URL/token/超时）、compose/agent-runtime 环境、测试与文档。
- 安全：Docker socket 只暴露给 sandbox 服务；agent-runtime 不持有 Docker socket；sandbox 无网络、无 host 挂载、只读根。
- 数据：workspace 命名卷仍是唯一持久化位置；无数据库 schema 变更。
- 兼容性：`AGENT_WORKSPACE_TOOLS_ENABLED=false` 默认行为不变；开启时必须部署 sandbox，属于**行为变化**（不再进程内执行）。
