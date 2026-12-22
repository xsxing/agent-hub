# Agent Hub（agent-hub）：Hub Server + Tool Bridge + Agent Runtime + Web Console

单仓库内的三个后端服务、gateway、工作区沙箱与一个 Web Console，Tool Bridge 通过 MCP 协议调用 Hub Server；数据统一存 PostgreSQL。
Agent Runtime 基于 LangGraph：agent 由“系统提示词 + 工具集 + 模型配置”声明，模型通过 function calling 自主选择工具；
状态由 Postgres checkpointer 持久化，支持事件、审批、checkpoint/回退、用户级 memory、
上下文压缩、工作区工具（按工作区容器隔离执行）与 planner/executor 编排；
支持可信图片资产的多模态聊天输入（内联 data URL 发送给视觉模型、历史按元数据恢复）与
基于 JSON Schema 的结构化输出校验（OpenAI `response_format` + 本地校验与纠正重试）；
并支持跨会话消息级引用与预览、流式阅读滚动控制、知识库未答问题提醒、运行中补充要求与点踩反馈回归用例导出。

| 目录 | 角色 | 默认端口 |
|---|---|---|
| `hub-server/` | Hub Server：MCP 服务端（Streamable HTTP `/mcp`、SSE `/sse`+`/messages/`；tools/resources/prompts/进度通知）+ 用户系统 | 8001 |
| `tool-bridge/` | Tool Bridge：调用方，进程内复用 MCP 会话调用 Hub Server 的工具，对外提供 REST 接口和命令行 | 8002 |
| `agent-runtime/` | Agent Runtime：AI agent 服务（LangGraph 运行时：chat / resume / general / planner / executor / planning） | 8003 |
| `sandbox/` | 工作区沙箱：按 `(user_id, workspace_id)` 创建/复用隔离容器执行 Terminal/FileEditor/Glob/Grep；唯一挂 Docker socket 的服务 | 不开放（compose 内部 8000） |
| `web-console/` | Web Console：Vue 3 前端源码（统一对话 `/agents/chat`、简历工作台、技能、知识库、管理页面与反馈回归用例） | 5173（Vite dev） |
| `gateway/` | Gateway：nginx 静态资源 + SPA fallback + `/api` 与 MCP（`/mcp`、`/sse`、`/messages/`）反向代理（整套应用唯一入口） | 8080 |

> 目录、Python 包和 compose 服务统一使用同一套名称：Hub Server=`hub-server/` / `hub_server`，
> Tool Bridge=`tool-bridge/` / `tool_bridge`，Agent Runtime=`agent-runtime/` / `agent_runtime`，
> Sandbox=`sandbox/`，Web Console=`web-console/`，Gateway=`gateway/`。
> JWT `issuer` 与 MCP `serverInfo.name` 统一为 `hub-server`；升级后旧令牌失效，需要重新登录。

## 界面预览

### 对话

![Agent Hub 统一对话页：按 agent 隔离的会话侧栏、每轮技能标识、技能调用、@ 文件引用、联网搜索、思考过程、用量、知识库引用与话题推荐](docs/images/app-chat.png)

> 统一对话页 `/agents/chat`：左侧为工作区与会话侧栏，默认只显示当前 agent 的会话，可切换到「全部」查看同工作区的跨 agent 会话；默认视图不重复显示 agent 徽标。顶部可切换 agent、模型与思考等级，并可绑定技能、知识库、开启联网搜索；
> 示例输入 `/backend-interviewer` 唤起「后端面试官」技能，每条回答前显示该轮技能（如「已加载技能：后端面试官」）；`/skill-name` 可出现在消息开头、中间或末尾，用 `@` 选择器引用工作区文件或同一工作区的其他会话（文件/会话切换），消息中展示技能、文件与会话 chip；
> 多轮使用不同技能时，每条回答前的标识按该轮快照/显式调用独立显示、互不覆盖；刷新历史后仍按轮恢复；
> 示例同时绑定「物流知识库」并开启联网搜索，回答引用 `shipping-policy.md` 的检索片段（来源见回答末尾），证明知识库在对话中的召回；
> 助手回答展示可折叠的「思考过程」，顶部「用量」面板展示输入/输出 token 与缓存命中率，并在会话加载、运行完成及流式过程中按模型调用实时更新；聊天与简历工作台共用同一套技能、文件引用、知识库、思考过程与用量能力；
> 对话控件为单行常驻：模型/思考、技能、知识库、联网搜索依次排列，搜索源通过联网搜索旁的 `▾` 选择，历史/回退为单独的「历史」按钮；窄屏时只在控件栏内横向滚动；
> 回复完成后，普通对话会按本轮话题生成 2–3 个可点击追问（示例为「偏远地区怎么界定 / 如何查询物流进度 / 能否加急发货」），点击即按普通消息发送并继续生成下一轮推荐；建议动作随 assistant 消息保存，刷新或切换会话后仍可恢复；简历对话继续使用原有的规则推荐。

#### 工具与审批步骤

![Agent Hub 对话步骤：工具调用、审批结果与步骤级回退](docs/images/app-chat-steps.png)

> 工具调用与审批以对话步骤展示，例如「工具 · list_resumes」「审批 · save_resume · 已批准」；每个步骤的 `⋯` 菜单可回退到此前或审批前，完整检查点历史在右侧「历史 / 回退」抽屉中查看。

#### 跨会话消息级引用

![选择会话后自定义勾选历史消息](docs/images/app-session-ref-picker.png)

![发送前的引用预览：消息、字符数、Token 与截断标记](docs/images/app-session-reference.png)

> `@` 选择器选中会话后，支持「引用最近对话」或「自定义选择历史消息」（单条、多条或连续区间）；发送前展示引用消息、字符数、预计 Token 消耗与截断标记，预览与发送共用同一套解析裁剪逻辑。
> 用户消息会保存本次实际引用内容的快照，历史消息中可展开「查看引用内容」；消息操作中还提供「引用到新会话 / 引用到已有会话」快捷入口。

#### 流式阅读滚动控制

![上翻阅读时暂停自动滚动并显示「回到最新」](docs/images/app-scroll-follow.png)

> 流式回答期间，停在底部时保持自动跟随；主动上翻后暂停自动滚动并保持阅读位置，右下角显示「↓ 回到最新」，即使回答结束也不强制跳底；点击按钮或手动滚回底部后恢复跟随。聊天页与简历工作台共用同一套滚动逻辑。

#### 运行中「补充要求」（mid-run steering）

![时间线中的补充要求与未应用提示](docs/images/app-mid-run-steering.png)

> 单 Agent 多步只读任务执行期间，输入框保持可用，发送按钮变为「补充要求」。补充要求在当前模型调用或工具/并行批次结束后、下一次模型调用前生效，旧计划中尚未启动的工具调用会被丢弃，已执行结果保留；
> 时间线记录「从第 N 步起已加入补充要求」，刷新后仍可恢复；运行在生效前结束时标记「未应用」，可一键作为下一条消息发送。

### 简历工作台

![Agent Hub 简历工作台：紧凑简历列表、单行对话控制栏与按位置插入图片的预览](docs/images/app-resume.png)

> `/resume` 左侧为紧凑的「我的简历」列表，选中项高亮，删除收进每行的 `⋯` 菜单；中间对话与右侧 Markdown 预览共用同一套模型/思考、技能、知识库、联网搜索与历史控件，顶部控件保持单行。
> 预览头部「插入图片」进入插入模式后，每个 `##` 章节、`【章节】` 区块前及末尾都会出现「+ 插入图片」插入点；点击任意插入点选择图片，图片以 `asset://` 引用写入该位置的 Markdown 并立即保存，位置完全由用户决定。

![按位置插入图片后的简历预览](docs/images/app-resume-insert.png)

> 固定头像上传已移除；简历图片统一走正文插入。上图示例在「个人简介」与「工作经历」之间插入了一张图片，保存后预览立即显示。

### 知识库

![Agent Hub 知识库：混合检索、候选数与重排结果](docs/images/app-knowledge.png)

> 知识库页 `/knowledge`：管理知识库与文档、查看入库状态，并用「检索片段」验证 jieba 词法 + BGE-M3 向量混合召回、候选配额与可选交叉编码器重排；可调整 `top_k` 与候选数；
> 右侧示例为「产品知识库」中 `refund-policy.md` 的「混合检索 + 重排」结果，片段按重排相关度展示。

#### 「有答案时提醒我」

![原回答旁的提醒与来源依据卡片](docs/images/app-answer-watch.png)

> 对知识库暂未回答的问题，可在原回答旁开启提醒（可改写为完整问题并选择已绑定知识库）。新文档入库后只检查该文档片段，先检索候选再严格判断是否能明确回答问题；相关但缺少答案不提醒，同一文档重复处理不重复提醒。
> 首次命中后在原回答旁展示依据卡片（文档、章节路径与原文摘录），支持查看原文与「根据新资料重新回答」。

### 反馈回归用例

![管理员反馈回归用例页面：上下文裁剪、规则校验与 JSONL 导出](docs/images/app-feedback-regression.png)

> 管理员在「反馈回归用例」页面可裁剪点踩反馈的对话上下文，填写参考答案并选择「完全相等 / 包含 / 正则匹配」规则；本地实时计算旧回答与参考答案两列的结果，无需请求模型。
> 仅当旧回答失败且参考答案通过时允许导出带 `expected` 的 JSONL；输入只包含原题与选中上下文，旧回答与参考答案留在评分侧，离线重跑关闭模型裁判也不会 `skipped`。

## 快速开始

两种启动方式任选其一；两种方式的**首次配置**相同（见本节末尾）。

### 方式 A：Docker Compose（推荐，一条命令）

需要 Docker。PostgreSQL、三个后端、工作区沙箱、gateway 与前端都由 `deploy/docker-compose.yml` 编排。

```bash
cd deploy
cp .env.example .env      # 至少填 JWT_SECRET；DEEPSEEK_API_KEY 可留空
docker compose up -d --build
docker compose ps         # 等 db/hub-server/tool-bridge/sandbox/agent-runtime 变为 healthy
```

打开 `http://localhost:8080`（gateway 唯一入口），登录后可从顶栏进入 `/agents`。

- 启动顺序：`db` → 一次性 `migrate-hub-server` / `migrate-agent-runtime`（自动执行 Alembic）→
  `hub-server` / `tool-bridge` → `agent-runtime` / `sandbox`（并行）→ `gateway`。
- `sandbox` 需要访问宿主机 Docker（挂 `/var/run/docker.sock`）；工作区工具默认关闭时不创建任何工作区容器。
- **依赖或迁移有变化时必须加 `--build`**（例如 `requirements.txt` / Dockerfile 变更），
  否则旧镜像里可能缺新包。
- 模型配置优先在 `/settings` 页面完成；`DEEPSEEK_API_KEY` 只是未配置时的环境变量回退。
- 服务组成、日志、停止与清理方式见 [`docs/operations.md`](docs/operations.md#docker-compose-部署)。

### 方式 B：本地三进程 + 前端

需要 Python 3.14+、Node.js、Docker（只用它跑 `db`）。

```bash
# 1) 依赖
uv sync
cd web-console && npm install && cd ..

# 2) 只起数据库
cd deploy && docker compose up -d db && cd ..

# 3) 迁移（新库、拉代码后、升级后都要执行）
uv run alembic -c hub-server/hub_server/alembic.ini upgrade head
uv run alembic -c agent-runtime/agent_runtime/alembic.ini upgrade head
```

**4) 准备一份固定的本地环境文件（只生成一次，不要每次重新生成）**：

```bash
if [ ! -f .env.local ]; then
  cat > .env.local <<EOF
JWT_SECRET=$(uv run python -c 'import secrets; print(secrets.token_hex(32))')
AGENT_RUNTIME_DATABASE_URL=postgresql+asyncpg://agent_hub:agent_hub_dev@127.0.0.1:5432/agent_runtime
# DEEPSEEK_API_KEY=sk-...   # 可选：不在 /settings 配置时的回退 Key
EOF
  chmod 600 .env.local
  grep -qxF '.env.local' .gitignore || printf '\n.env.local\n' >> .gitignore
fi
```

> **`JWT_SECRET` 必须固定**：模型配置里的 API Key 用它派生 Fernet 密钥加密；换掉后旧 Key 解不开，
> 需要去 `/settings` 重填一次 Key。三个服务里只有**Hub Server**需要它；Tool Bridge / Agent Runtime 不读。
> `if [ ! -f .env.local ]` 保证只在首次生成，不会覆盖已有值。
> **如果已经保存过模型配置**，请把当前在用的 `JWT_SECRET` 写进 `.env.local`（不要重新生成）；
> 若已经换了，去 `/settings` 重填一次 Key 即可。

三个终端（Hub Server / agent 先 source 同一份 `.env.local`；Tool Bridge 不读它，直接起）：

```bash
# 终端 1：Hub Server（读 JWT_SECRET；ASGI/uvicorn，同时提供 /api 与 /mcp、/sse）
set -a; source .env.local; set +a
uv run uvicorn hub_server.asgi:app --host 0.0.0.0 --port 8001 --access-log

# 终端 2：Tool Bridge（默认 HUB_SERVER_MCP_URL 指向 127.0.0.1:8001/mcp）
uv run uvicorn tool_bridge.app:app --host 0.0.0.0 --port 8002 --workers 4 --access-log

# 终端 3：agent（读 AGENT_RUNTIME_DATABASE_URL；Key 可在 /settings 配）
set -a; source .env.local; set +a
uv run uvicorn agent_runtime.app:app --host 0.0.0.0 --port 8003 --workers 4 --access-log
```

前端（另开终端）：

```bash
cd web-console
npm run dev        # http://localhost:5173
# 从别的机器/容器访问时：
# npm run dev -- --host 0.0.0.0 --port 5173
```

浏览器 MCP / 自动化验收使用 3000 端口，给 gateway 增加一个端口映射即可：

```bash
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.browser.yml up -d gateway
# 浏览器访问 http://127.0.0.1:3000（8080 仍可用）
```

三个服务都用 uvicorn 启动；Windows 上同样可用上面的命令（uvicorn 原生支持）。需要单进程调试时把 `--workers 4` 去掉即可。数据库连接串：Hub Server `HUB_SERVER_DATABASE_URL`（默认连本机 `hub_server`），agent `AGENT_RUNTIME_DATABASE_URL`（默认 `agent_runtime`）。

### 首次配置（两种方式相同）

1. 注册**第一个用户** → 自动成为管理员。
2. 点击右上角头像 → 「模型配置」进入 `/settings`：选供应商（DeepSeek / GLM / 自定义）→ 地址自动带出 →
   填 API Key → **测试连接并拉取模型** → 选模型 → 保存。
3. GLM 不支持思考等级（页面自动隐藏）；供应商 `/models` 不可用时用内置清单兜底。
4. 换供应商后保存必须重新填 Key（旧 Key 通常对新供应商无效）。
5. 打开 `/agents` 进入通用 agent 页：可切换 `chat` / `resume` / `general` / `planner` /
   `executor` / `planning`，每个 agent 的会话相互隔离；`/chat` 重定向到统一对话页 `/agents/chat`，`/resume` 保留独立简历工作台。

## 核心使用

### 认证与 MCP

所有 REST 与 MCP 请求都带 `Authorization: Bearer <access_token>`：access token 为 JWT（30 分钟），refresh token 用于续期，Tool Bridge 原样转发身份给 Hub Server。注册、登录、命令行与完整示例见 [`docs/api-reference.md`](docs/api-reference.md#使用方式)。

| 传输 | 路径 | 说明 |
|---|---|---|
| Streamable HTTP | `POST /mcp` | 默认传输；Tool Bridge 使用它 |
| SSE | `GET /sse` + `POST /messages/` | 长连接事件流；`/messages/` 发送 JSON-RPC 请求 |

- 经 gateway（推荐给外部客户端）：`http://<主机>:8080/mcp`、`http://<主机>:8080/sse` + `/messages/`
- 直连 Hub Server（本地/排障）：`http://127.0.0.1:8001/mcp`、`/sse` + `/messages/`

### 主要页面

- `/agents/chat`：统一对话（工作区、会话、模型/思考等级、技能/知识库绑定与联网搜索开关、跨会话引用、流式滚动与运行中补充要求）。
- `/resume`：简历工作台（复用同一套对话、滚动、引用与知识库能力）。
- `/skills`、`/knowledge`、`/knowledge/tasks`：技能、知识库与入库任务中心。
- `/settings`、`/prompts`、`/users`、`/observability`、`/memories`：管理员模型配置、提示词版本/AB 实验、用户管理、观测与用量，以及用户记忆管理。
- `/feedback-regression`（管理员）：从点踩反馈整理回归用例、本地校验规则并导出带 `expected` 的 JSONL。

### 聊天 / 简历的联网搜索

- 对话页与简历页顶部提供「联网搜索」开关，**默认关闭**，状态随会话保存；关闭时行为与原来完全一致。
- `AGENT_WEB_SEARCH_PROVIDER=auto`（默认）：DeepSeek 对话模型使用 DeepSeek Search/Fetch；
  GLM/custom 等模型在配置 Tavily Key 后使用 Tavily Search/Extract。也可显式设为 `deepseek` / `tavily`。
- 会话级「搜索源」可在自动 / DeepSeek / Tavily 之间切换：DeepSeek 模型默认仍走 DeepSeek，
  但单个会话可以切到 Tavily 做对比测试；选择随会话保存。
- 开启后模型可调用 `web_search` / `read_url`，回答应带 Markdown 来源链接；搜索或抓取失败只返回
  工具错误并继续回答，不阻塞会话。
- 配置见 `deploy/.env.example` 的 `AGENT_WEB_SEARCH_*` 与 `TAVILY_API_KEY`。DeepSeek 模型可直接
  复用模型 Key；GLM/custom 需要单独的 Tavily Key。
- 计费：DeepSeek 约 $0.75/千次成功请求，Tavily 每月 1000 免费 credits、之后约 $0.008/credit；
  会话默认关闭，只有用户主动开启才会产生调用。

## 文档索引

| 文档 | 内容 |
|---|---|
| [`docs/architecture.md`](docs/architecture.md) | 总体架构、请求与编排流程、数据模型、认证方案 |
| [`docs/api-reference.md`](docs/api-reference.md) | 各服务 REST 接口、MCP 工具/资源/提示、工作区接口、错误约定 |
| [`docs/operations.md`](docs/operations.md) | Docker Compose 部署、管理员配置、数据库、环境变量、清理、BGE-M3、已知限制 |
| [`docs/development.md`](docs/development.md) | 依赖与 requirements.txt、pre-commit、测试、新增工具、目录结构 |
| [`docs/agent-framework.md`](docs/agent-framework.md) | Agent Runtime 内部设计：LangGraph 图、工具、审批、checkpoint、memory、技能、知识库与联网搜索 |
| [`docs/evals.md`](docs/evals.md) | 离线评测回归：JSONL 用例格式、CLI、RAG 指标、基线比较与反馈导出衔接 |
| [`docs/prompt-injection-defense.md`](docs/prompt-injection-defense.md) | 提示词注入防护：威胁模型、信任边界、来源传播、sink 策略、审批与红队 |
| [`docs/async-service-migration.md`](docs/async-service-migration.md) | FastAPI/ASGI 实现约定（错误体、异步会话、线程池边界、测试写法） |
| [`web-console/README.md`](web-console/README.md) | 前端安装、联调、页面行为与手动验收清单 |

### 部署前须知

- 工作区工具（Terminal/FileEditor/Glob/Grep）默认关闭；开启后由 `sandbox` 在工作区容器内执行，`sandbox` 需要挂载 Docker socket（高权限，只应在受信任宿主机部署）。
- 用户系统是演示规模，没有登录限流、邮箱验证与找回密码；生产环境令牌必须走 HTTPS。
- 未配置自建模型时，聊天与简历内容会发送到第三方模型 API，请勿粘贴敏感信息。
- 完整限制清单见 [`docs/operations.md#已知限制`](docs/operations.md#已知限制)。
