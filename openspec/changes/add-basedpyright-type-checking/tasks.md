# Tasks

## 1. 依赖与配置

- [x] 1.1 在根 `pyproject.toml` 的 `[dependency-groups].dev` 加入 `basedpyright>=1.40.2`，运行 `uv lock` 更新 `uv.lock`；验证 `uv run basedpyright --version` 输出版本，且 `git diff --stat uv.lock` 显示锁文件已更新。
- [x] 1.2 在根 `pyproject.toml` 增加 `[tool.basedpyright]`：`include` 为四个后端包、`exclude` 排除 `**/alembic/versions/**` 与 `**/__pycache__`、`typeCheckingMode = "standard"`、`pythonVersion = "3.14"`、`venvPath = "."`、`venv = ".venv"`；验证 `uv run basedpyright --stats` 的分析文件数约 162，诊断数量与设计中的 22 个基线一致。

## 2. 修复既有类型诊断

- [x] 2.1 `agent-runtime/agent_runtime/framework/llm.py`：把 `FakeGateway.script` 的元素类型改为 `LLMResponse | tuple[...]`，保留 `_pop_response` 的归一化分支；验证 `uv run basedpyright` 中该文件无诊断，且 `uv run pytest tests/test_agent_framework_api.py tests/test_agent_streaming.py tests/test_skills_runtime.py -q` 通过。
- [x] 2.2 `agent-runtime/agent_runtime/framework/agent.py`：在边界把 `input_state` 收窄为 `AgentGraphState`，让 `_run_config` 返回 `RunnableConfig`，并把 `resume` 中的 `effective_thread` / `run_id` 收窄为 `str`；验证该文件无诊断，且 `uv run pytest tests/test_agent_framework_runtime.py tests/test_agent_framework_api.py tests/test_agent_framework_integration.py -q` 通过。
- [x] 2.3 `agent-runtime/agent_runtime/app.py`：为 lifespan 退出时的 `memory_tasks` 局部变量标注 `list[asyncio.Task[Any]]`；验证该文件无诊断，且 `uv run pytest tests/test_agent_app.py -q` 通过。
- [x] 2.4 `agent-runtime/agent_runtime/sink_policy/rules.py`：把 `getattr(...) or ()` 的结果显式收窄为 `tuple[str, ...]`；验证该文件无诊断，且 `uv run pytest tests/test_sink_policy.py tests/test_sink_policy_redteam.py -q` 通过。
- [x] 2.5 `agent-runtime/agent_runtime/checkpoints/fork.py`：把 `RunnableConfig` 改为从 `langchain_core.runnables` 公开导入；验证该文件无诊断，且 `uv run pytest tests/test_agent_checkpoint_fork.py -q` 通过。
- [x] 2.6 `agent-runtime/agent_runtime/knowledge/jobs.py`：让 `_require_write` 显式返回 `tuple[KbJob, KnowledgeBase, KbDocument]`，消除 `Row` 解包赋值告警；验证该文件无诊断，且 `uv run pytest tests/test_knowledge_jobs.py -q` 通过。
- [x] 2.7 `agent-runtime/agent_runtime/knowledge/parsers/docx.py`：对 `paragraph.style.name` 使用 `(paragraph.style.name or "")`；验证该文件无诊断，且 `uv run pytest tests/test_knowledge_parsers.py -q` 通过。
- [x] 2.8 `sandbox/docker_sandbox.py`：对 `inspector(name)` 使用 `cast(dict[str, Any], ...)`；验证该文件无诊断，且 `uv run pytest tests/test_sandbox_service.py tests/test_agent_workspace_sandbox.py -q` 通过。
- [x] 2.9 `tool-bridge/tool_bridge/pool.py`：把 connector 的返回类型改为 `AsyncIterator[ClientSession]`（或 `AsyncIterator[Any]`），修复 `@asynccontextmanager` 与 `async with` 告警；验证该文件无诊断，且 `uv run pytest tests/test_mcp_pool.py -q` 通过。
- [x] 2.10 全量确认 `standard` 模式零诊断：运行 `uv run basedpyright` 退出码为 0；若仍需豁免，只允许带规则名与理由的行级 `# pyright: ignore[<rule>]`。

## 3. 接入提交与 CI

- [x] 3.1 在 `.pre-commit-config.yaml` 增加本地 `basedpyright` 钩子（`entry: uv run basedpyright`、`language: system`、`types: [python]`、`pass_filenames: false`），并更新文件顶部注释；验证 `uv run pre-commit run basedpyright --all-files` 退出码为 0。
- [x] 3.2 在 `.github/workflows/ci.yml` 的 Mypy 步骤后增加 `Basedpyright` 步骤（`run: uv run basedpyright`）；验证 `uv run pre-commit run check-yaml --all-files` 通过，并检查步骤顺序与命令正确。
- [x] 3.3 更新 `docs/development.md` 的检查工具说明、单独运行命令与目录结构注释，补充 pre-commit/CI 中的 basedpyright；验证文档中写出的 `uv run basedpyright`、`uv run mypy`、`uv run pre-commit run --all-files` 均可按原样执行。

## 4. 集成验证

- [x] 4.1 运行 `uv run basedpyright`、`uv run mypy`、`uv run ruff check .`，确认三者均退出码为 0。
- [x] 4.2 在本地数据库可用时运行 `uv run pytest -q`，确认类型修复未改变运行时行为；若本地无数据库，由 CI 的 Pytest 步骤覆盖。
- [ ] 4.3 提交后观察 CI：`Ruff`、`Mypy`、`Basedpyright`、`Pytest` 全部通过。

## Workflow follow-up

- 评审通过并合并后，归档 `add-basedpyright-type-checking` 变更。
- 归档后确认 `openspec/specs/` 未新增内容（本次为 `skip_specs: true` 的纯工具链变更）。
