# Proposal

## Why

README 已增长到 1091 行，并与 `docs/agent-framework.md`（598 行）在请求流程、环境变量、API、部署等内容上大量重复。新读者很难在千行文档里快速找到"怎么启动"和"细节去哪里查"；维护时同一事实分散在多处，容易改一处漏一处。本次是纯文档整理，不改变任何运行时代码或行为。

## What Changes

- 将 `README.md` 从 1091 行压缩为约 200–300 行的入口页，只保留：项目简介与服务清单、最短可用启动路径（Docker Compose / 本地三进程）、首次配置、核心使用入口（认证与 MCP）、文档索引。
- 新增按主题拆分的 `docs/` 文档，承接从 README 移出的细节：
  - `docs/architecture.md`：总体架构图、模块设计、一次 agent 请求流程、工具与编排、数据模型、认证方案。
  - `docs/api-reference.md`：Hub Server / Agent Runtime / Tool Bridge 接口清单、MCP tools/resources/prompts、工作区接口、错误约定。
  - `docs/operations.md`：Docker Compose 部署、完整环境变量表、数据库、日志与清理、可选 BGE-M3 embedding、已知限制。
  - `docs/development.md`：依赖与 `requirements.txt`、pre-commit、测试、新增工具、目录结构。
- 去重：README 中与 `docs/agent-framework.md` 重复的部分改为链接；`agent-framework.md` 继续作为 agent 运行时的详细设计文档。环境变量与 API 各只保留一个权威来源，其余文档链接过去。
- 更新 `docs/agent-framework.md` 等文档中指向 README 旧章节的交叉引用。
- 保留现有截图、界面预览与中文（zh-CN）表达。
- 不修改任何代码、接口、环境变量默认值或运行时行为。

## Capabilities

### New Capabilities

无。本 change 是纯文档整理，不引入新的系统行为，在 `.openspec.yaml` 中设置 `skip_specs: true`。

### Modified Capabilities

无。现有能力规范不受影响。

## Impact

- 文档：`README.md`、新增 `docs/architecture.md`、`docs/api-reference.md`、`docs/operations.md`、`docs/development.md`，更新 `docs/agent-framework.md` 的交叉引用。
- 代码、接口、依赖、部署配置：无变化。
- 兼容性风险：README 的旧章节锚点可能被外部引用；仓库内（如 `web-console/README.md`、`docs/`）指向 README 的链接需要在整理时逐一核对。
