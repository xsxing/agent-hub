# Proposal

## Why

仓库现有 `mypy` 只覆盖基础检查，而后端大量使用 LangGraph、SQLAlchemy、Pydantic、MCP 等动态类型库；参数类型不匹配、`None` 访问、异步上下文误用等问题往往要等到运行时或测试才暴露。basedpyright 基于 pyright 的推断引擎，对未完整注解的代码也能给出更准确的检查，且执行速度快，适合放进提交前钩子与 CI。以 `standard` 模式试跑当前四个后端包，已得到 22 个可定位的真实诊断，说明现在引入的修复成本可控。

## What Changes

- 在根 `pyproject.toml` 的 dev 依赖组加入 `basedpyright`，并更新 `uv.lock`。
- 新增 `[tool.basedpyright]` 配置：检查四个后端包（`hub-server`、`tool-bridge`、`agent-runtime`、`sandbox`），使用 `standard` 模式，排除 Alembic 生成的迁移文件。
- 在 `.pre-commit-config.yaml` 增加本地 `basedpyright` 钩子，与现有 `mypy` 钩子并行。
- 在 `.github/workflows/ci.yml` 增加 `Basedpyright` 步骤，失败时阻断 CI。
- 修复 `standard` 模式暴露的 22 个既有类型诊断；优先修正真实类型问题，仅在第三方类型存根限制下使用带理由的 `# pyright: ignore[<rule>]`。
- 更新 `docs/development.md` 与相关配置注释中的检查工具说明。
- 明确不改变任何运行时行为、REST/MCP 接口、数据库结构或部署产物；`mypy` 保持运行。

## Capabilities

### New Capabilities

- 无。该变更只涉及开发期静态检查工具链，不改变可观察的系统行为；按 OpenSpec 约定在 `.openspec.yaml` 中设置 `skip_specs: true`。

### Modified Capabilities

- 无。

## Impact

- 依赖：dev 依赖新增 `basedpyright`（其 PyPI wheel 自带 Node 运行时），不进入各服务的 `requirements.txt` 与 Docker 镜像。
- 配置：`pyproject.toml`、`uv.lock`、`.pre-commit-config.yaml`、`.github/workflows/ci.yml`、`docs/development.md`。
- 代码：修复 9 个文件中的 22 个类型诊断，不改变运行时逻辑。
- 开发流程：本地提交与 CI 各新增一道阻塞检查，预计增加数秒执行时间；开发者需要保持新增代码通过 `standard` 模式检查。
