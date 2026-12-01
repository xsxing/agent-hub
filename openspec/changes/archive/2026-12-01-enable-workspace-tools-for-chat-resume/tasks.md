# Tasks

## 1. Agent 配置与提示词

- [x] 1.1 `framework/presets/chat.py` 设置 `workspace_tools=True`。验证：`/api/agents/chat/chat` 在全局开关打开时工具包含 terminal/file_editor/glob/grep。
- [x] 1.2 `framework/presets/resume.py::make_agent` 设置 `workspace_tools=True`，保留简历 REST 工具。验证：resume 工具列表同时包含简历工具与工作区工具。
- [x] 1.3 `app.py::_agent_with_workspace` 在工具源存在时向 system prompt 注入工作区使用说明；全局关闭时不注入。验证：相关 agent 测试通过，系统提示词包含工作区说明。

## 2. 规格、文档与测试

- [x] 2.1 更新 `agent-workspace` 规格：移除 chat/resume 禁止启用工作区工具的限制，允许按配置启用；更新 README 与 `docs/agent-framework.md` 的“chat/resume 永不启用”表述与安全边界。验证：文档与实现一致。
- [x] 2.2 更新 `tests/test_agent_framework_api.py::test_workspace_tools_gated_by_env_and_preset`：chat 在开关打开时包含工作区工具；补充 resume 断言；更新其他相关测试。验证：`uv run pytest -q tests/test_agent_framework_api.py tests/test_agent_workspace.py tests/test_agent_workspace_sandbox.py` 通过。

## 3. 验证、部署与归档

- [x] 3.1 运行完整校验：`uv run pytest -q`、`uv run ruff check .`、`uv run mypy`、`cd web-console && npm run build`。验证：全部通过。
- [x] 3.2 部署远端 agent-runtime（gateway 无需重建），浏览器在 `/chat` 让 agent 创建文件 → 处理审批 → 工作区文件出现并可下载。验证：浏览器操作记录/截图。
- [x] 3.3 归档该 OpenSpec change 并同步规格。验证：`openspec validate --specs --strict` 通过，无活跃 change。

## Workflow follow-up

- Commit and push after review if requested.
