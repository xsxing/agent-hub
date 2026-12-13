# Proposal

## Why

`workspace-sandbox` 的实现、requirements 和运行文档已经统一为“按 `(user_id, workspace_id)` 隔离”，但 Purpose、compose 注释和若干代码注释/错误文本仍写“按会话隔离 / 会话工作区 / 会话总量”。这会让读者以为容器和配额仍以 session 为作用域，也与 `workspace-sandbox` spec 中“容器 MUST 只按工作区归属，MUST NOT 提供会话作用域容器”直接矛盾。

当前实现已由测试覆盖：`tests/test_sandbox_service.py` 与 `tests/test_agent_workspace_sandbox.py` 共 81 个用例通过，其中包含“同一工作区跨会话复用容器”“不同工作区隔离”“只删除目标工作区容器”等断言。本次只修正措辞，不改行为。

## What Changes

- 修正 `openspec/specs/workspace-sandbox/spec.md` 的 Purpose：把“按会话隔离的容器”改为“按工作区隔离的容器”。按 OpenSpec 规则，Purpose 变更直接编辑主 spec，不走 delta。
- 修正 `deploy/` 下的 sandbox 注释（`docker-compose.yml`、`.env.example`）：容器作用域从 `(user_id, session_id)` / “会话”改为 `(user_id, workspace_id)` / “工作区”，挂载说明改为“当前工作区子目录”，容器上限说明改为“工作区容器”。
- 修正 `sandbox/` 包内仍在按会话描述作用域或配额的文本：`__init__.py`、`pyproject.toml`、`Dockerfile`、`service.py`、`runtime/workspace_ops.py`、`docker_sandbox.py` 的目录创建错误文本。
- 修正 `agent-runtime/agent_runtime/framework/workspace.py` 中把工作区称为“会话工作区 / 会话根 / 会话总量 / 会话隔离容器”的 docstring、工具描述和错误文本。
- 更新 `tests/test_agent_workspace_sandbox.py` 中过时的注释/docstring；不改变测试逻辑与断言。
- 保留所有指“聊天会话”的正确用法：`session_id` 审计、`同一工作区的所有会话共享目录`、`会话标题`、POSIX“会话进程组”等。
- 不修改任何运行逻辑、接口、环境变量、数据库或消息结构。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

无。`workspace-sandbox` 的 requirements 已经按工作区描述，不需要 delta；本次只修正该 capability 的 Purpose，按 OpenSpec 规则直接编辑主 spec。`.openspec.yaml` 设置 `skip_specs: true`。

## Impact

- 规范：`openspec/specs/workspace-sandbox/spec.md` 的 Purpose 文本。
- 部署与代码文本：`deploy/docker-compose.yml`、`deploy/.env.example`、`sandbox/`、`agent-runtime/agent_runtime/framework/workspace.py`、相关测试注释。
- 行为、API、依赖、数据库与配置：无变化。
- 验证：运行 `uv run pytest tests/test_sandbox_service.py tests/test_agent_workspace_sandbox.py -q`（当前 81 passed）；全量 grep 确认表示隔离作用域或配额的“会话”措辞已消除。
