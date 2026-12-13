# Design

## Context

- 后端是 uv workspace：根 `pyproject.toml` 管理成员与 dev 依赖，`uv.lock` 锁定版本；各子项目的 `requirements.txt` 由 `scripts/requirements.sh` 导出，只用于 Docker 构建。
- 现有检查链：pre-commit 运行文件卫生、`ruff check --fix`、`ruff format`、`mypy`；CI 运行 `ruff check .`、`uv run mypy`、`pytest -q`。
- `[tool.mypy]` 的 `files` 覆盖 `hub-server/hub_server`、`tool-bridge/tool_bridge`、`agent-runtime/agent_runtime`、`sandbox`，并排除 `alembic/versions`。
- 已用 basedpyright 1.40.2（基于 pyright 1.1.414）对上述范围做只读试跑：`standard` 模式分析 162 个文件，得到 22 个 error、0 个 warning，约 6 秒完成。诊断集中在 9 个文件，均可定位到具体代码。
- Python 版本为 3.14；basedpyright 的 PyPI wheel 会带上 `nodejs-wheel-binaries`，不依赖系统 Node。

## Goals / Non-Goals

**Goals:**

- 在不改变运行时行为的前提下，把 basedpyright 的 `standard` 检查固定到本地提交与 CI 两条路径。
- 保持与 mypy 并行：两者独立配置、独立失败，互不依赖对方的规则。
- 让四个后端包在 `standard` 模式下零诊断，为后续提升严格度建立干净基线。

**Non-Goals:**

- 不替换或删除 mypy。
- 不在本次纳入 `tests/`、`scripts/`、Alembic 迁移文件。
- 不启用 `recommended` / `strict`，不要求补齐所有未注解函数。
- 不改变任何服务接口、数据库、部署文件或 Docker 镜像内容。

## Decisions

### 1. basedpyright 与 mypy 并行，而非替换

- 决策：dev 依赖、pre-commit 钩子与 CI 步骤都新增 basedpyright，现有 mypy 配置与钩子保持不变。
- 理由：mypy 当前已通过，保留它可避免一次性迁移风险；basedpyright 提供 pyright 的推断能力与更快反馈。两者独立运行，任一失败都会阻断提交/CI。
- 备选方案：
  - 用 basedpyright 替换 mypy：变更面更大，需要迁移现有 19 处 `# type: ignore` 并重新验证，留到独立变更评估。
  - 只提供本地命令、不接 pre-commit/CI：无法形成约束，不作为首选。

### 2. 配置放在根 `pyproject.toml`，使用 `standard` 模式

```toml
[tool.basedpyright]
include = [
    "hub-server/hub_server",
    "tool-bridge/tool_bridge",
    "agent-runtime/agent_runtime",
    "sandbox",
]
exclude = ["**/alembic/versions/**", "**/__pycache__"]
typeCheckingMode = "standard"
pythonVersion = "3.14"
venvPath = "."
venv = ".venv"
```

- 理由：与 `[tool.ruff]` / `[tool.mypy]` 同处一个文件，单一事实来源；`include` 与 mypy 的 `files` 对齐，避免范围漂移；`venvPath` / `venv` 让编辑器与命令行都解析到同一个 `.venv`。
- 备选方案：
  - 独立的 `basedpyrightconfig.json`：多一个配置文件，容易与 `pyproject.toml` 的 mypy/ruff 配置脱节。
  - `recommended` 或 `strict`：试跑表明现有动态类型代码会产生大量 `Unknown`/`Any` 告警，不适合作为首次落地基线。
  - `basic`：检查过弱，无法覆盖本次发现的参数类型、异步上下文等问题。

### 3. 修复现有 22 个诊断，而不是写 baseline 或全局豁免

- 决策：在引入检查的同一次变更里修掉 22 个 error，`standard` 模式下以零诊断作为验收条件。
- 理由：数量小且都能定位到真实代码；`--writebaseline` 会把既有问题固化成一份需要维护的基线文件，新手容易误以为检查已通过；全局关闭规则会削弱检查价值。
- 修复策略：优先修正类型注解、使用公开导入、消除不可达分支；只有第三方类型存根无法表达时才使用带规则名与理由的 `# pyright: ignore[<rule>]`。

| 文件 | 诊断 | 处理方式 |
|---|---|---|
| `agent-runtime/agent_runtime/app.py:768` | `Never` is not awaitable | 为 `memory_tasks` 的局部变量加 `list[asyncio.Task[Any]]` 注解 |
| `agent-runtime/agent_runtime/framework/llm.py:126` | `Never` is not iterable | 测试会直接向 `FakeGateway.script` 追加二元组；把属性类型改为 `list[LLMResponse \| tuple[...]]`，保留归一化分支 |
| `agent-runtime/agent_runtime/sink_policy/rules.py:65` | `Never` is not iterable | 把 `getattr(...) or ()` 的结果显式收窄为 `tuple[str, ...]` |
| `agent-runtime/agent_runtime/checkpoints/fork.py:17` | `RunnableConfig` 私有导入 | 改为从 `langchain_core.runnables` 公开导入 |
| `agent-runtime/agent_runtime/framework/agent.py`（7 处） | `ainvoke` 输入/config 与 `run_id` 类型 | 把 `input_state` 在边界 `cast` 为 `AgentGraphState`；`_run_config` 返回 `RunnableConfig`；`effective_thread` 收窄为 `str` |
| `agent-runtime/agent_runtime/knowledge/jobs.py:243,263` | `Row` 解包赋值 | `_require_write` 显式返回 `tuple[KbJob, KnowledgeBase, KbDocument]` |
| `agent-runtime/agent_runtime/knowledge/parsers/docx.py:31,33` | `style.name` 可能为 `None` | 使用 `(paragraph.style.name or "")` |
| `sandbox/docker_sandbox.py:755` | 返回 `object` | 对 `inspector(name)` 使用 `cast(dict[str, Any], ...)` |
| `tool-bridge/tool_bridge/pool.py:133,311,479`（6 处） | 异步上下文管理器签名不匹配 | 把 connector 返回类型改为 `AsyncIterator[ClientSession]`（或 `AsyncIterator[Any]`） |

### 4. 豁免策略

- 只允许行级 `# pyright: ignore[<rule>]`，必须写明原因，并尽量限定到单条语句。
- 禁止文件级或目录级关闭 `reportGeneralTypeIssues` 等核心规则；禁止把 `typeCheckingMode` 降为 `basic`/`off`。
- `# type: ignore` 继续由 mypy 使用；本次不启用 `reportUnnecessaryTypeIgnoreComment`，避免与 mypy 专用豁免互相冲突。

### 5. 执行入口：pre-commit 本地钩子 + CI 步骤

- pre-commit：

```yaml
  - repo: local
    hooks:
      - id: basedpyright
        name: basedpyright
        entry: uv run basedpyright
        language: system
        types: [python]
        pass_filenames: false
```

- CI 在 Mypy 之后增加：

```yaml
      - name: Basedpyright
        run: uv run basedpyright
```

- 理由：与 mypy 钩子相同的 `language: system` 模式，复用 `uv sync` 后的项目环境；`pass_filenames: false` 让 basedpyright 按 `include` 全量分析，而不是只检查 staged 文件，避免漏掉跨文件类型错误。
- 备选方案：使用第三方 pre-commit 镜像仓库：需要额外维护版本，且难以保证与 `uv.lock` 的 Python 环境一致。

### 6. 依赖只进 dev 组，不进入运行时镜像

- 决策：在根 `[dependency-groups].dev` 加入 `basedpyright>=1.40.2`，由 `uv lock` 更新锁文件；不修改 `scripts/requirements.sh` 与各子项目 `requirements.txt`。
- 理由：basedpyright 只是开发期工具；Docker 构建通过 `uv export --no-dev` 导出依赖，天然不会包含它。
- Node 运行时由 `basedpyright` 的 wheel 依赖 `nodejs-wheel-binaries` 提供，CI 只需 `uv sync --frozen`。

## Risks / Trade-offs

- [第三方类型存根误报] → 仅对确认是存根限制的语句使用带理由的行级 ignore；升级依赖时重新评估。
- [basedpyright 与 mypy 对 `# type: ignore` 的处理不同] → 保持两套工具独立；不启用会互相冲突的 unused-ignore 规则。
- [CI 时间增加] → 本地 162 个文件约 6 秒；新增耗时可接受，必要时后续用 `--threads` 并行。
- [动态框架升级引入新诊断] → 视为正常回归信号，优先修代码；确属 stubs 问题时再加最小豁免。
- [`standard` 不检查未注解函数体] → 本次目标是基础类型安全与工具链落地；提升到 `recommended` 作为后续独立变更。

## Migration Plan

1. 在根 `pyproject.toml` 加入 dev 依赖并运行 `uv lock`，提交更新后的 `uv.lock`。
2. 写入 `[tool.basedpyright]` 配置。
3. 修复 22 个既有诊断，逐文件验证。
4. 增加 pre-commit 钩子与 CI 步骤。
5. 更新 `docs/development.md` 与 `.pre-commit-config.yaml` 顶部注释。
6. 本地验证：`uv run basedpyright`、`uv run mypy`、`uv run ruff check .`、`uv run pre-commit run --all-files`；CI 观察 `Basedpyright` 步骤。
7. 回滚：直接回退本次提交即可；没有运行时或数据迁移影响。

## Open Questions

- 是否在后续变更中把 `agent-runtime` 提升到 `recommended` 并逐步覆盖 `tests/`？本次不阻塞，先用 `standard` 建立稳定基线。
