# Tasks

## 1. 修正主 spec Purpose

- [x] 1.1 修改 `openspec/specs/workspace-sandbox/spec.md` 的 Purpose：把“按会话隔离的容器”改为“按工作区隔离的容器”，其余句子保持不变；验证：`grep -n "按会话隔离" openspec/specs/workspace-sandbox/spec.md` 无结果，且 `openspec validate workspace-sandbox --type spec --strict` 通过。

## 2. 修正部署与 sandbox 包文本

- [x] 2.1 修改 `deploy/docker-compose.yml` 与 `deploy/.env.example` 的 sandbox 注释：容器作用域改为 `(user_id, workspace_id)`，挂载说明改为“当前工作区子目录”，容器上限说明改为“工作区容器”；验证：`grep -n "按会话隔离\|按会话创建\|user_id, session_id\|当前会话的 workspace\|会话容器" deploy/docker-compose.yml deploy/.env.example` 无结果。
- [x] 2.2 修改 `sandbox/__init__.py`、`sandbox/pyproject.toml`、`sandbox/Dockerfile` 中“按会话创建/会话容器/每个会话”的描述；验证：`grep -rn "按会话\|会话容器" sandbox/__init__.py sandbox/pyproject.toml sandbox/Dockerfile` 无结果。
- [x] 2.3 修改 `sandbox/service.py` 的“会话参数”、`sandbox/docker_sandbox.py` 的“会话工作区 / 无法创建会话工作目录”、`sandbox/runtime/workspace_ops.py` 的“该会话的 workspace / 会话总字节 / 会话总量 / 会话文件数 / 会话总大小”等文本，统一为“工作区/请求参数”；验证：`grep -rn "会话工作区\|会话总\|会话文件数\|无法创建会话" sandbox` 无结果，且 `uv run pytest tests/test_sandbox_service.py -q` 通过。

## 3. 修正 agent-runtime 工作区模块与测试文本

- [x] 3.1 修改 `agent-runtime/agent_runtime/framework/workspace.py` 中把工作区称为“会话工作区 / 会话根 / 会话总量 / 会话隔离容器”的模块 docstring、工具描述、配额与 scope 错误文本；保留“同一工作区的所有会话共享该目录”“整个会话进程组”等正确用法；验证：`grep -n "会话工作区\|会话根\|会话总量\|会话总大小\|会话文件数\|会话隔离容器\|工作区与会话不匹配\|未配置会话工作区" agent-runtime/agent_runtime/framework/workspace.py` 无结果，且剩余的“会话”逐条属于聊天会话/审计/process session。
- [x] 3.2 修改 `tests/test_agent_workspace_sandbox.py` 中过时的注释与 docstring（请求体字段、会话目录），不改变测试逻辑与断言；验证：`grep -n "会话目录\|{user_id, session_id, arguments}" tests/test_agent_workspace_sandbox.py` 无结果，且文件中的“会话”均指聊天会话。

## 4. 验证

- [x] 4.1 运行 sandbox 测试；验证：`uv run pytest tests/test_sandbox_service.py tests/test_agent_workspace_sandbox.py -q` 结果为 81 passed。
- [x] 4.2 全量检索目标措辞并逐条分类；验证：`grep -rn "按会话隔离\|会话工作区\|会话根\|会话总量\|会话总字节\|会话总大小\|会话文件数\|会话工作目录\|工作区与会话不匹配\|未配置会话工作区\|会话容器" deploy sandbox agent-runtime/agent_runtime/framework/workspace.py tests/test_agent_workspace_sandbox.py` 无结果；`grep -rn "会话" deploy/.env.example deploy/docker-compose.yml sandbox agent-runtime/agent_runtime/framework/workspace.py` 的剩余项均能解释为聊天会话、session_id 审计或 process session；`agent-runtime` 其他模块中的“会话根/会话工作区”（FileStore、file_refs、orchestration）属于会话级语义，保留。
- [x] 4.3 复核改动范围；验证：`git diff --stat -- openspec/specs/workspace-sandbox/spec.md deploy sandbox agent-runtime/agent_runtime/framework/workspace.py tests/test_agent_workspace_sandbox.py` 只包含文本改动，不含逻辑/接口/数据模型；工作区中其余 `docs/`、`README.md` 改动属于已完成的 `fix-tool-calling-docs`，不在本 change 范围；`git diff --check` 通过；`openspec validate fix-sandbox-workspace-wording --strict` 通过。

## Workflow follow-up

- 评审通过后归档该 change；由于设置了 `skip_specs: true`，归档不会产生 spec delta。
- 归档后复查 Purpose 与部署注释仍为“按工作区”。
