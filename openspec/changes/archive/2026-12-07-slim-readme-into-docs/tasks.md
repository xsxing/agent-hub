# Tasks

## 1. 盘点与骨架

- [x] 1.1 按 design.md 的文档划分，建立「README 章节 → 落点」映射清单（覆盖 README 全部 `##`/`###` 标题），核对每个章节都有唯一落点；验证方式：清单行数覆盖 `grep -c '^##\|^###' README.md` 的全部标题，无“待定”项。
- [x] 1.2 创建 `docs/architecture.md`、`docs/api-reference.md`、`docs/operations.md`、`docs/development.md` 的文档骨架（标题 + 一句话 Purpose）；验证方式：四个文件存在且 `grep '^# '` 各返回 1 个一级标题。

## 2. 迁移参考类内容

- [x] 2.1 将 README「总体架构」整节（设计图、模块设计、一次 agent 请求流程、工具与编排流程、数据模型）和「认证方案」迁入 `docs/architecture.md`；验证方式：逐代码块比对，原文中的架构图/流程图/数据模型与认证要点全部存在，文档内相对链接可打开。
- [x] 2.2 将 README「使用方式」（注册登录、Tool Bridge 命令行与 REST、直接调 MCP）和「接口清单」（Hub Server、MCP 工具、Tool Bridge、技能、知识库、Agent Runtime、工作区、错误约定）迁入 `docs/api-reference.md`；验证方式：核对接口表条目与迁移前 README 一一对应，curl/CLI 示例原样可执行（命令与参数未改）。
- [x] 2.3 将 README「Docker Compose 部署」「数据库」「环境变量」「用户管理与模型配置」「已知限制」，以及「工作区存储与升级迁移」，迁入 `docs/operations.md`；验证方式：环境变量表条目数与迁移前 README 一致（逐行比对），Compose/清理/embedding 命令原样保留，「已知限制」条目无遗漏。
- [x] 2.4 将 README「依赖与 requirements.txt」「代码检查（pre-commit）」「测试」「新增一个工具」「目录结构」迁入 `docs/development.md`；验证方式：命令与目录树原样保留，文档中的相对路径（如 `scripts/requirements.sh`、`docs/agent-framework.md`）在仓库中真实存在。

## 3. 去重与交叉引用

- [x] 3.1 更新 `docs/agent-framework.md`：把「环境变量」一节改为指向 `docs/operations.md` 的环境变量表，「API」一节改为指向 `docs/api-reference.md`，并把“具体命令见根 README「Docker Compose 部署」”等引用改到 `docs/operations.md`；验证方式：`docs/agent-framework.md` 不再包含第二份完整环境变量表或 API 清单，新增链接目标存在。
- [x] 3.2 核对并更新仓库内指向 README 旧章节的引用（至少在 `web-console/README.md`、`docs/agent-framework.md` 中检索 `README.md`、`见上文`、`见下方` 等措辞），把仍有效的改为新文档链接，删除已冗余的重复段落；验证方式：`grep -rn "README.md" --include='*.md' .` 的结果中不存在指向已删除章节的链接。

## 4. 重写 README 入口页

- [x] 4.1 按 design.md 决策 2 重写 `README.md`：保留简介与服务/端口表、快速开始（Compose 与本地三进程）、首次配置、认证与 MCP 最短入口、界面预览、文档索引；所有参考型细节改为链接；验证方式：README 只引用不复制环境变量总表、完整 API 表、目录结构。
- [x] 4.2 校验 README 入口页：行数 ≤ 300（`wc -l README.md`），两张截图引用仍为 `docs/images/app-chat.png` 与 `docs/images/app-knowledge.png`，文档索引中的每个链接都指向存在的文件/章节。

## 5. 一致性验收

- [x] 5.1 运行链接检查：提取 README 与四篇新文档中的相对 Markdown 链接（含锚点），确认目标文件存在且锚点标题可匹配；验证方式：检查脚本输出 0 个失效链接。
- [x] 5.2 用 1.1 的映射清单逐条回勾，确认迁移后任意事实只有一个权威来源（环境变量只在 `docs/operations.md`，REST/MCP 接口只在 `docs/api-reference.md`，agent 运行时细节只在 `docs/agent-framework.md`）；验证方式：映射清单全部勾选，`grep` 抽查不再出现重复表格。
- [x] 5.3 通读新旧文档做最终校对：术语与服务名一致（Hub Server / Tool Bridge / Agent Runtime / Sandbox / Web Console / Gateway），截图说明仍准确，语言为中文；验证方式：逐篇通读并记录 0 处术语不一致或失效描述。

## Workflow follow-up

- 整理完成并通过评审后归档本 change（`openspec archive slim-readme-into-docs`）。
