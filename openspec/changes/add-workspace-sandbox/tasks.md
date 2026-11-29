# Tasks

## 1. sandbox 服务与镜像

- [x] 1.1 新增 `sandbox/` 子项目（`pyproject.toml`、服务入口、配置）并加入 uv workspace；验证 `uv sync` 后 `uv run python -c "import sandbox"` 成功。
- [x] 1.2 新增 `sandbox/Dockerfile` 与镜像内容：bash/coreutils/grep/find/python3 + `workspace_ops.py`；验证 `docker build -f sandbox/Dockerfile .` 成功，容器内 `/bin/bash`、`python3`、`grep`、`find` 可用。
- [x] 1.3 服务健康端点与内部 token 配置；验证无 token 返回 401，带 token 返回 200。

## 2. 容器编排

- [x] 2.1 用 Docker SDK 实现按 `(user_id, session_id)` 创建/启动/复用/移除容器；固定镜像、labels、`--network none`、`--read-only`、`--tmpfs /tmp`、非 root、cap-drop、no-new-privileges、pids/memory/cpu 限制。验证：假 Docker 客户端单测断言参数；真实 Docker 创建成功。
- [x] 2.2 挂载 workspace 子目录：优先 `volume-subpath=<user_id>/<session_id>`；检测旧 Docker 并回退为 volume `Mountpoint` 子目录 bind。验证：只挂该会话目录，跨会话不可见。
- [x] 2.3 `docker exec` 执行 terminal 与 `workspace_ops.py`，超时杀进程组、输出截断；验证：正常命令、超时、非零退出、超大输出。

## 3. 工具 API 与 helper

- [x] 3.1 `POST /v1/tools/<tool>`：校验内部 token、`user_id`、`session_id`、工具名与参数；返回 `{ok,text,data}`。验证：四个工具、非法工具、非法参数、无 token 的测试。
- [x] 3.2 `workspace_ops.py` 实现 file_editor/glob/grep：路径必须在 `/workspace` 内、拒绝 `..`/绝对路径/符号链接越界、配额与输出上限；验证：路径逃逸、跨会话、配额、正常读写/搜索。
- [x] 3.3 错误文本不泄漏宿主路径/Docker 细节；验证：错误响应与日志检查。

## 4. Agent Runtime 集成

- [x] 4.1 新增配置：`AGENT_WORKSPACE_SANDBOX_URL`、token、idle/max、memory/cpus/pids、超时；启用工作区但未配置 sandbox 时启动失败。验证：配置单测与启动失败测试。
- [x] 4.2 `WorkspaceToolSource` 改用 `SandboxHttpToolSource`：请求 sandbox API，保持四个工具的参数、结果与 `Observation` 形状；验证：假 sandbox 客户端单测，工具名/参数/错误映射一致。
- [x] 4.3 compose 增加 `sandbox` 服务、Docker socket、workspace 卷、内部 token、无宿主机端口；agent-runtime 加 `depends_on` 与 sandbox URL。验证：`docker compose config` 与 `up -d --wait` 全 healthy。

## 5. 生命周期与安全边界

- [x] 5.1 空闲 TTL、最大容器数、LRU 回收：验证容器数不超过上限，空闲容器被移除，后续按需重建。
- [x] 5.2 会话删除/保留期清理：按 labels 移除容器，不误删其他会话；验证清理脚本/周期任务测试。
- [x] 5.3 安全边界：sandbox API 不发布宿主机端口、只接受内部 token；Docker socket 仅在 sandbox 服务；agent-runtime 无 socket。验证：宿主机不可直连、无 token 401、compose 检查。

## 6. 隔离与回归测试

- [x] 6.1 网络隔离：容器内 `curl`/`wget`/socket 连接外部与 compose 服务均失败；验证：网络测试通过。
- [x] 6.2 文件系统隔离：只读根、非 root、tmpfs、宿主路径不可读、跨会话目录不可见；验证：安全测试通过。
- [x] 6.3 资源限制：内存/CPU/pids/超时/输出上限触发可读错误，agent-runtime 不受影响；验证：限制测试通过。
- [x] 6.4 回归：关闭工作区工具时四个工具不出现；开启后 Terminal/FileEditor/Glob/Grep 正常；聊天/知识库/技能不受 sandbox 故障影响。验证：`uv run pytest -q` 相关用例通过。

## 7. 文档与远端验证

- [x] 7.1 更新 README / `docs/agent-framework.md`：sandbox 架构、容器规格、配置项、网络/文件限制、Docker socket 风险、开启/关闭方式。验证：文档命令可执行，配置项与代码一致。
- [x] 7.2 远端 `192.168.192.14` 部署 sandbox 并冒烟：四工具正常、网络失败、跨会话不可见、容器清理、compose 全 healthy。验证：记录容器参数与测试结果。

## Workflow follow-up

- 完成 review 后归档 `add-workspace-sandbox`。
- 默认保持工作区工具关闭；生产启用前必须完成 6.1–6.3 的安全验证。
