# Spec Delta

## MODIFIED Requirements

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
