# README 内容映射清单

用于任务 1.1/5.2：README 每个 `##` / `###` / `####` 章节的唯一下落。

| README 章节（原行号） | 新落点 | 处理方式 |
|---|---|---|
| 标题、简介、服务/端口表、命名说明（1–20） | `README.md` | 保留并精简 |
| 界面预览（22–36） | `README.md` | 保留 |
| 总体架构 / 设计图（53–96） | `docs/architecture.md` | 迁移 |
| 模块设计（98–122） | `docs/architecture.md` | 迁移 |
| 一次 agent 请求流程（124–147） | `docs/architecture.md` | 迁移 |
| 工具与编排流程（149–174） | `docs/architecture.md` | 迁移 |
| 数据模型（176–197） | `docs/architecture.md` | 迁移 |
| 认证方案（199–212） | `docs/architecture.md` | 迁移；README 留摘要 + 链接 |
| 快速开始 / 方式 A：Docker Compose（214–237） | `README.md` | 保留并精简 |
| 方式 B：本地三进程 + 前端（239–311） | `README.md` | 保留并精简 |
| 首次配置（313–321） | `README.md` | 保留 |
| Agent Runtime 说明（323–333） | `docs/agent-framework.md` | 合并去重；README 链接 |
| 工作区存储与升级迁移（335–345） | `docs/operations.md`（迁移/回滚）+ `docs/agent-framework.md` 5.2（设计） | 迁移/去重 |
| LangGraph agent 运行时（347–380） | `docs/agent-framework.md` | 合并去重；README 链接 |
| 知识库文件格式与限制（382–394） | `docs/agent-framework.md` 3.6 | 合并去重；README 链接 |
| 聊天 / 简历会话的知识库、技能与 `/` 触发（396–409） | `web-console/README.md`（前端行为）+ `docs/agent-framework.md` 3.5/3.6（运行时） | 合并去重 |
| 用户管理与模型配置（411–455） | `docs/operations.md`（管理员配置）+ `docs/api-reference.md`（接口） | 迁移 |
| 依赖与 requirements.txt（457–462） | `docs/development.md` | 迁移 |
| 使用方式 / 1. 注册并登录（464–476） | `docs/api-reference.md` | 迁移 |
| 使用方式 / 2. 命令行（478–492） | `docs/api-reference.md` | 迁移 |
| 使用方式 / 3. REST 接口（494–517） | `docs/api-reference.md` | 迁移 |
| 使用方式 / 4. 直接调 MCP（519–555） | `docs/api-reference.md` | 迁移；README 留入口表 |
| 接口清单 / Hub Server（557–580） | `docs/api-reference.md` | 迁移 |
| 接口清单 / MCP 工具（582–597） | `docs/api-reference.md` | 迁移 |
| 接口清单 / Tool Bridge（599–605） | `docs/api-reference.md` | 迁移 |
| 接口清单 / 技能接口（607–616） | `docs/api-reference.md` | 迁移 |
| 接口清单 / 知识库接口（618–633） | `docs/api-reference.md` | 迁移 |
| 接口清单 / Agent Runtime（638–663） | `docs/api-reference.md` | 迁移 |
| 接口清单 / 工作区接口（665–686） | `docs/api-reference.md` | 迁移 |
| 新增一个工具（688–698） | `docs/development.md` | 迁移 |
| 数据库（700–710） | `docs/operations.md` | 迁移 |
| 环境变量（712–778） | `docs/operations.md` | 迁移为唯一来源（合并 `agent-framework.md` 第 7 节独有的 agent 变量） |
| 代码检查（780–801） | `docs/development.md` | 迁移 |
| 测试（803–831） | `docs/development.md` | 迁移 |
| 目录结构（833–898） | `docs/development.md` | 迁移 |
| Docker Compose 部署（900–978） | `docs/operations.md` | 迁移 |
| 可选：BGE-M3 embedding（980–1018） | `docs/operations.md` | 迁移 |
| 已知限制（1063–1091） | `docs/operations.md` | 迁移 |

**覆盖检查**：`grep -cE '^#{2,4} ' README.md` = 36（含 3 个 `####`），上表按内容块对应全部 36 个标题，无“待定”项。
