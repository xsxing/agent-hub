# workspace-sandbox Specification

## Purpose

把 Agent Runtime 的工作区工具放进按工作区隔离的容器中执行，限制文件系统、网络与资源访问，同时保持现有工具参数、结果与错误语义。

## Requirements

### Requirement: 工作区工具在沙箱容器中执行

启用工作区工具时，Terminal / FileEditor / Glob / Grep 的所有执行 MUST 发生在该工作区的 sandbox 容器内；Agent Runtime MUST NOT 在自身进程内执行这些操作。

#### Scenario: Terminal 在沙箱内执行
- **WHEN** 用户触发 `terminal` 工具
- **THEN** 命令在工作区 sandbox 容器内运行，返回 stdout/stderr/exit_code/truncated

#### Scenario: 文件工具在沙箱内执行
- **WHEN** 用户触发 `file_editor`、`glob` 或 `grep`
- **THEN** 操作由工作区 sandbox 容器处理，返回与改动前一致的文本与错误形状

### Requirement: 文件系统隔离

sandbox 容器 MUST 只能访问该工作区的目录；MUST NOT 挂载宿主目录、其他工作区目录或 Docker socket；根文件系统 MUST 只读，临时目录使用 tmpfs；进程 MUST 以非 root 用户运行。

#### Scenario: 跨会话访问
- **WHEN** 工作区 A 的容器尝试访问工作区 B 的目录
- **THEN** 路径不可见或访问被拒绝，不返回其他工作区内容

#### Scenario: 宿主路径访问
- **WHEN** 命令尝试访问 `/etc`、`/proc` 之外的宿主路径或挂载点
- **THEN** 访问被只读根/命名空间限制，不暴露宿主数据

#### Scenario: 路径穿越
- **WHEN** 文件工具收到 `..`、绝对路径或符号链接越界
- **THEN** 返回路径安全错误，不执行读写

### Requirement: 网络隔离

sandbox 容器 MUST 使用无网络模式（`--network none`）；容器内命令 MUST 无法访问互联网、compose 服务或宿主机端口。

#### Scenario: 外网访问
- **WHEN** 命令尝试访问外部 HTTP/HTTPS 地址
- **THEN** 网络请求失败，工具返回命令失败/超时

#### Scenario: 内部服务访问
- **WHEN** 命令尝试访问 `db`、`hub-server`、`tool-bridge` 等服务
- **THEN** 连接失败，不泄漏内部服务

### Requirement: 资源限制与配额

sandbox MUST 限制 CPU、内存、pids、单次执行时间、输出大小、单文件大小、workspace 总大小与文件数；超限 MUST 返回可读错误，不得影响 Agent Runtime 进程。

#### Scenario: 命令超时
- **WHEN** Terminal 命令超过配置超时
- **THEN** 进程被终止，返回 timeout 错误与已捕获输出

#### Scenario: 资源超限
- **WHEN** 命令或文件写入超过内存/文件数/大小限制
- **THEN** 操作失败并返回配额/资源错误

### Requirement: 容器生命周期与归属

sandbox 服务 SHALL 按工作区复用容器，使用 labels 标记用户与工作区；MUST 支持空闲超时、最大容器数与会话删除/保留期清理；不同工作区 MUST 不共享容器，同一工作区的不同会话 MUST 复用同一容器；容器 MUST 只按工作区归属，MUST NOT 提供会话作用域容器或旧会话挂载。

#### Scenario: 复用容器
- **WHEN** 同一工作区的多个会话连续执行工作区工具
- **THEN** 复用同一个 sandbox 容器，不重复创建

#### Scenario: 空闲回收
- **WHEN** 容器空闲超过配置超时
- **THEN** 容器被停止并移除，后续操作按需重建

#### Scenario: 跨会话隔离
- **WHEN** 两个工作区同时使用工作区工具
- **THEN** 各自拥有独立容器与独立 workspace 挂载

#### Scenario: 同工作区共享挂载
- **WHEN** 同一工作区的会话 A 和会话 B 使用工作区工具
- **THEN** 两个会话看到同一份 workspace 文件

#### Scenario: 缺少工作区标识
- **WHEN** sandbox 请求未携带 `workspace_id`
- **THEN** 请求被拒绝，不创建容器、不执行工具

### Requirement: 失败降级

sandbox 服务不可达、容器启动失败或 Docker API 错误时，工作区工具 MUST 返回可读错误；Agent Runtime 的聊天、知识库与技能主流程 MUST 继续可用；MUST NOT 静默回退到进程内执行。

#### Scenario: sandbox 不可达
- **WHEN** Agent Runtime 无法连接 sandbox 服务
- **THEN** 工作区工具返回错误观察，普通对话继续

#### Scenario: 未配置 sandbox
- **WHEN** 工作区工具已启用但未配置 sandbox URL
- **THEN** 启动失败或工具返回明确配置错误，不使用进程内实现

### Requirement: Docker 与服务端安全边界

Docker socket MUST 只挂载给 sandbox 服务；Agent Runtime MUST NOT 持有 Docker socket。sandbox API MUST 不向宿主机发布端口，并要求内部服务令牌；MUST 只允许固定镜像与受控容器参数。

#### Scenario: 外部访问 sandbox API
- **WHEN** 未携带内部服务令牌或来自非 compose 网络的请求
- **THEN** 返回 401/403，不创建容器、不执行命令

#### Scenario: 容器参数
- **WHEN** sandbox 服务创建容器
- **THEN** 使用固定镜像、无网络、非 root、只读根、无 host 挂载、cap-drop 与资源限制
