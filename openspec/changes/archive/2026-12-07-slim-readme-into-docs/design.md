# Design

## Context

当前 `README.md` 有 1091 行，`docs/agent-framework.md` 有 598 行，两者在以下内容上重复：一次 agent 请求流程、数据模型、环境变量、API 清单、Docker Compose 与本地开发命令。`docs/async-service-migration.md` 只覆盖服务实现约定，不涉及产品文档。仓库还通过 `web-console/README.md`（266 行）承载前端细节。

约束：

- 文档语言为中文（zh-CN），结构标题保留英文。
- 现有截图（`docs/images/app-chat.png`、`docs/images/app-knowledge.png`）与界面预览需要保留。
- 本次不改代码、接口、环境变量默认值或部署配置。
- `docs/superpowers/` 下的历史 plan 是过程记录，不参与本次整理。

## Goals / Non-Goals

**Goals:**

- README 压缩到约 200–300 行，作为唯一入口页：能回答"这是什么、怎么最快跑起来、下一步看哪篇"。
- 每类事实只有一个权威来源，其他文档用相对链接引用，避免再次漂移。
- 从 README 移出的信息全部有落点，不丢内容。

**Non-Goals:**

- 不重写文档的技术内容或改变其结论。
- 不引入 MkDocs/VitePress 等文档站点工具。
- 不重新组织 `docs/agent-framework.md` 的技术章节（只更新指向 README 的交叉引用）。
- 不翻译成英文，不调整截图本身。

## Decisions

### 1. 按读者意图拆分文档，而不是按服务拆分

新增四篇文档：

| 文档 | 回答的问题 | 承接的 README 内容 |
|---|---|---|
| `docs/architecture.md` | 系统由什么组成、一次请求怎么走 | 总体架构、设计图、模块设计、请求流程、工具与编排、数据模型、认证方案 |
| `docs/api-reference.md` | 每个服务暴露哪些接口/工具 | 接口清单、MCP tools/resources/prompts、工作区接口、错误约定、Tool Bridge REST |
| `docs/operations.md` | 怎么部署、配置、运维 | Docker Compose 部署、环境变量总表、数据库、日志与清理、可选 BGE-M3、已知限制 |
| `docs/development.md` | 怎么开发、测试、扩展 | 依赖与 requirements.txt、pre-commit、测试、新增工具、目录结构 |

**理由**：读者通常带着"架构 / 调接口 / 部署运维 / 开发扩展"四类意图之一进来，按意图分文件比按 `hub-server/`、`tool-bridge/` 等服务分文件更少重复——认证、网关路由、跨服务流程天然横跨多个服务。

**备选方案**：按服务建四篇文档。缺点是跨服务流程（JWT 透传、gateway 路由、MCP 调用链）无处安放，容易在多篇里重复。

### 2. README 内联保留"最短启动路径"，细节外链

README 保留：项目简介与服务/端口表、Docker Compose 一条命令启动、本地三进程启动、首次配置（注册管理员 + `/settings`）、认证与 MCP 调用入口、文档索引。测试、环境变量全表、完整 API、目录结构等一律外链。

**理由**：新用户的最小成功路径不应依赖跳转；而"查某个环境变量默认值"这类需求本来就该去专门的参考文档。

**备选方案**：README 只留简介和链接。缺点是首次上手需要连跳两三次，体验变差。

### 3. 环境变量与 API 采用单一权威来源

- 环境变量：`docs/operations.md` 的表为唯一来源；`docs/agent-framework.md` 的"环境变量"一节改为指向该表（或仅保留 agent 独占且表中未覆盖的少量条目并注明来源）。
- REST API 与 MCP 能力：`docs/api-reference.md` 为唯一来源；`docs/agent-framework.md` 的 API 一节改为链接。

**理由**：这两类内容最容易随代码变化而漂移，必须只有一处可编辑。

### 4. README 是文档索引，不额外建 `docs/README.md`

README 末尾用一张表列出四篇主题文档和两篇现有设计文档的适用场景。不新增 `docs/index.md`，避免出现两个入口。

### 5. 交叉引用使用相对路径 + 章节名，不依赖行号或易变的锚点

`docs/agent-framework.md` 里"具体命令见根 README「Docker Compose 部署」"这类引用改为指向 `docs/operations.md` 的相应章节。新文档之间用相对链接（如 `[环境变量](operations.md#环境变量)`）。

### 6. 一致性验收以"内容映射清单"为准

tasks 中维护一张 README 章节 → 新落点的映射表；实现时逐条勾掉，确保没有内容在搬运中丢失。同时用行数（README ≤ 300 行）和链接可达性做客观验收。

## Risks / Trade-offs

- [搬运过程中遗漏内容] → tasks 中的章节映射清单逐条核对；整理后对新文档做一次通读比对。
- [外部或仓库内旧链接指向 README 的旧锚点而失效] → 整理时检查仓库内所有 `README.md#...` 引用；对 README 中被移走的常用章节，可在入口页文档索引处保留同名链接，外部引用无法控制，接受该风险。
- [README 与 docs 再次漂移] → 单一来源规则（决策 3）加上 README 只做摘要，后续修改只改权威文档。
- [README 被压得过短，反而需要更多跳转] → 保留快速开始与首次配置完整步骤，只把参考型内容外链。
- [`docs/agent-framework.md` 与新增文档边界模糊] → 明确 `agent-framework.md` 只负责 agent 运行时内部设计，architecture.md 负责整体视角；两者重叠处用链接而非复制。

## Migration Plan

纯文档变更，无部署与数据迁移。一次性提交；如需回滚，`git revert` 该提交即可恢复原 README 与文档状态。

## Open Questions

无。
