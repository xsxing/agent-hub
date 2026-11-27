# mcp-demo 增加 AI Agent（聊天 + 简历生成）与前端界面 — 设计文档

日期：2026-11-26
状态：已批准（用户确认按推荐方案实施）
修订：2026-11-27 前端拆为独立项目 `mcp-demo-frontend`（用户确认，详见下文“约束”与“目录结构”）
修订：2026-11-27 数据库全部改用 PostgreSQL，应用与数据库统一由 Docker Compose 部署（用户确认，详见“数据存储与部署”）

## 意图与背景

mcp-demo 目前是"项目一（MCP 服务端 + 用户系统）+ 项目二（MCP 调用方 REST 服务）"的演示。
现在要让它更像一个完整的 AI 应用：加一个**项目三（agent 服务）**，内含两个 agent——
日常聊天 agent 和简历生成 agent——再配一个**前端界面**来使用它们。

用户已确认的关键决策（对话中拍板）：

- **LLM 供应商：DeepSeek**（deepseek-chat），API Key 通过环境变量 `DEEPSEEK_API_KEY` 提供。
- **简历交互：两者都支持**——可以先粘贴已有素材一次成稿，也可以对话式补充修改。
- **产出形式：Markdown + 在线预览**（前端渲染，不写 Word/PDF 导出）。
- **简历存储：作为 MCP 工具入库**（项目一注册 save_resume / list_resumes 等工具，存 PostgreSQL，按用户隔离）。
- **前端：独立 Vue 项目**（项目四），不做 Flask 托管的单页 HTML。
  （2026-11-27 修订：前后端是两个项目——后端 `mcp-demo`、前端 `mcp-demo-frontend`，目录平级、各自独立的 git 仓库。）

方案 A 的整体形态（用户在四个选项中选了 A，即本文档描述的方案）：

```
Vue 前端（项目四，端口 5173）
   │  HTTP + JWT Bearer（用户在项目一注册/登录拿到的 access token）
   ▼
Agent 服务（项目三，Flask，端口 8003）
   │  1. 直接调 DeepSeek API（openai 兼容协议，chat.completions）
   │  2. 通过项目二的 REST 接口间接调 MCP 工具（写简历、查简历）
   ▼
项目二（8002）──MCP──▶ 项目一（8001）
```

项目三的两个 agent：

- **chat agent（日常聊天）**：纯对话，带最近若干轮的上下文记忆，不调工具。
- **resume agent（简历生成）**：能调工具（save_resume、list_resumes），
  支持两种起步方式——直接粘贴素材让 LLM 结构化成简历，或对话式逐步收集信息后生成。

## 目标

- 登录用户能在网页上跟 chat agent 闲聊，多轮上下文连贯。
- 登录用户能让 resume agent 帮忙生成简历：粘贴素材一次成稿，或对话式收集，
  生成结果以 Markdown 展示并左右分栏实时预览渲染效果。
- 生成的简历入库（项目一 PostgreSQL），用户可以查看自己的简历列表、打开历史简历继续编辑。
- 保持现有项目一、项目二的接口不变；新功能全部加在新目录里，老代码只做必要的小改动。

## 非目标 / 反目标

- 不做 Word/PDF 导出。
- 不做简历模板市场、多主题切换。
- 不做 agent 之间的编排/路由（用户在前端明确选择用哪个 agent，不做自动意图识别分发）。
- 不做项目三自己的用户体系（身份完全复用项目一的 JWT）。
- 不改项目一现有工具（orders 等）的行为。
- 不做多用户实时协作、消息推送（SSE/WebSocket）——聊天用普通 HTTP 请求/响应即可。
- 不做 SQLite 历史数据迁移到 PostgreSQL 的脚本（演示项目：直接在空的 PostgreSQL 上初始化建表）。

## 约束

- Python 3.10+，与现有两个项目同一套技术栈：Flask + PostgreSQL（驱动 psycopg 3）。
  （2026-11-27 修订：存储由 SQLite 改为 PostgreSQL，项目一的接口与行为不变。）
- 部署用 Docker Compose（2026-11-27 修订）：后端仓库根目录的 `docker-compose.yml` 统一管理数据库与全部应用服务。
- DeepSeek 走 OpenAI 兼容协议（`https://api.deepseek.com`，模型 `deepseek-chat`），
  用 `openai` Python SDK 访问，API Key 从环境变量 `DEEPSEEK_API_KEY` 读取，代码里不落盘。
- 项目三调用 MCP 工具时**通过项目二的 REST 接口**（`/api/tools/<name>/call`），
  不直接连项目一的 /mcp——保持"项目三是项目二的又一个消费者"这个演示叙事。
- 前端 Vue 3 + Vite，是独立项目：目录 `/mnt/d/work/mcp-demo-frontend`，与后端 `mcp-demo` 平级，
  各自独立的 git 仓库；后端 `mcp-demo` 里不放前端代码。前端独立构建，产物可由项目三托管或独立部署。
- 聊天消息/简历内容在 DeepSeek 与项目三之间传输属于第三方 API 调用，文档中注明数据出境到 DeepSeek。

## 备选方案（已讨论后选定 A）

- **A（选定）：独立 agent 服务（项目三）+ 独立 Vue 前端**。
  每个关注点一个进程，架构最清晰，也最能延续"多项目协作"的演示主题。代价是多一个服务要启动。
- **B：agent 逻辑塞进项目二**。少一个进程，但项目二从"纯转发层"膨胀成业务服务，模糊了它的角色定位。
- **C：前端直连 DeepSeek，后端只做工具代理**。少一层转发，但 API Key 必须暴露到浏览器，
  且聊天记忆/agent 逻辑放前端，刷新即丢，不符合"简历入库"的目标。

选 A 的理由：用户在备选方案阶段明确选了 A（"选A"），且该方案与"简历作为 MCP 工具入库"
"独立 Vue 前端"等已确认决策最自洽。

## 设计

### 目录结构（新增部分）

```
mcp-demo/
├── agent/                    项目三：agent 服务（Flask，端口 8003）
│   ├── __init__.py
│   ├── app.py                应用入口：路由、CORS、错误处理
│   ├── wsgi.py               gunicorn 入口
│   ├── deepseek.py           DeepSeek 客户端封装（openai SDK，兼容协议）
│   ├── chat_agent.py         聊天 agent：多轮上下文，无工具
│   ├── resume_agent.py       简历 agent：工具调用（经项目二 REST）
│   ├── mcp_tools.py          项目二 REST 的工具代理（调 /api/tools/<name>/call）
│   ├── history.py            会话与消息存储（PostgreSQL，agent 自己的库 mcp_demo_agent）
│   └── requirements.txt      flask, openai, requests, gunicorn
├── docs/superpowers/specs/   本设计文档
├── tests/                    新增 agent 服务的测试（mock DeepSeek + 项目二）
├── Dockerfile                项目一/二/三共用（构建参数指定入口模块）
├── docker-compose.yml        db + server + client + agent + web
├── .dockerignore
└── .env.example              compose 用到的环境变量样例（真实 .env 不入库）

mcp-demo-frontend/            项目四：前端项目（独立 git 仓库，与后端 mcp-demo 平级）
├── package.json
├── vite.config.js            dev 代理 /api → 8001（认证）/ 8003（agent）
├── index.html
├── Dockerfile                node 构建 + nginx 托管静态产物
├── nginx.conf                反向代理（与 vite dev 代理同规则）
├── .dockerignore
└── src/
    ├── main.js
    ├── App.vue               布局：登录 / agent 选择 / 聊天区
    ├── api.js                fetch 封装（带 Bearer token）
    ├── router.js             vue-router：/login、/chat、/resume
    ├── stores/auth.js        Pinia：token、用户信息、登出
    ├── views/
    │   ├── LoginView.vue         登录/注册页
    │   ├── ChatView.vue          日常聊天页（气泡式对话）
    │   └── ResumeView.vue        简历页（对话 + Markdown 预览）
    └── components/
        ├── MessageBubble.vue     单条消息气泡
        └── ResumePreview.vue     Markdown 渲染预览（marked + 样式）
```

### 项目三：agent 服务（Flask，端口 8003）

**身份与鉴权**：项目三自己不签发令牌。请求头 `Authorization: Bearer <access_token>`
原样转发给项目一 `/api/auth/me` 验证并取用户信息，无效则 401。不做本地缓存。

**DeepSeek 客户端（deepseek.py）**：
- 用 `openai` SDK，`base_url=https://api.deepseek.com`，`api_key` 取 `DEEPSEEK_API_KEY`。
- 一个函数 `chat(messages, tools=None, temperature=0.3) -> (content, tool_calls)`。
- 未配置 API Key 时启动即报错退出（fail fast），不静默降级。

**聊天 agent（chat_agent.py）**：
- system prompt：一个友好的日常聊天助手。
- 会话内保留最近 N=20 轮（40 条消息）作为上下文，超出截断最旧的。

**简历 agent（resume_agent.py）**：
- system prompt 说明职责：帮用户生成/优化 Markdown 简历。
- 支持两种起步：用户粘贴大段素材 → LLM 一次结构化成 Markdown；或对话逐步收集。
  两种方式对 agent 是同一件事：都是对话，只是首条用户消息形态不同，无需分支逻辑。
- **工具**（经 mcp_tools.py 走项目二 REST，工具定义给 DeepSeek，由 SDK 的 tool_calls 驱动）：
  - `save_resume(title, content)` → 调项目一的 `save_resume` MCP 工具入库。
  - `list_resumes()` → 调 `list_resumes`，返回用户已保存的简历摘要。
- agent 循环：LLM 返回 tool_calls → 执行 → 把结果作为 tool role 消息回传 → 直到 LLM 给出最终文本。
  最大循环 8 次防死循环。

**项目一新增 MCP 工具（orders.py 旁边新建 resumes.py）**：
- `save_resume(title: str, content: str) -> dict`：保存/更新简历，归属 current_user。
  同名则更新（用 title 做幂等键，表上加 `UNIQUE(user_id, title)` 约束）。
- `list_resumes(limit: int = 20) -> list`：当前用户的简历列表（id、title、updated_at，不含全文）。
- `get_resume(resume_id: int) -> dict`：取一份简历全文。
- `delete_resume(resume_id: int) -> dict`：删除自己的简历。
- 建表：`resumes(id, user_id, title, content, created_at, updated_at, UNIQUE(user_id, title))`，
  建表语句加进 db.py；`mcp_server/app.py` 里补一行 `from . import resumes` 以触发工具注册。
  （PostgreSQL：自增主键用 `GENERATED ALWAYS AS IDENTITY`，时间列用 `TIMESTAMPTZ DEFAULT now()`，
  同名更新用 `INSERT ... ON CONFLICT (user_id, title) DO UPDATE ... RETURNING *`。）

**打开历史简历继续编辑**：resume agent 的工具只有 save/list（不拿全文），由前端
`GET /api/resume/<id>` 取全文后，作为首条用户消息注入新会话（如"这是我的简历《xx》，请基于它继续优化"），
不需要给 agent 加读全文的工具。

**REST 接口（项目三，前缀 /api）**：

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | /api/chat | 聊天 agent。`{session_id?, message}` → `{session_id, reply}` |
| GET  | /api/chat/<session_id>/messages | 恢复会话历史（仅本人会话） |
| POST | /api/resume/chat | 简历 agent。`{session_id?, message}` → `{session_id, reply}` |
| GET  | /api/resume/chat/<session_id>/messages | 恢复会话历史（仅本人会话） |
| GET  | /api/resume/list | 简历列表（转发项目一 list_resumes） |
| GET  | /api/resume/<id> | 简历全文（转发 get_resume） |
| DELETE | /api/resume/<id> | 删除简历 |
| GET  | /health | 健康检查 |

session_id 由服务端生成（uuid4），首次请求可不带。会话与消息存 PostgreSQL（项目三自己的库 `mcp_demo_agent`），
同一 session 的消息按时间排序作为上下文。会话归属用户，A 用户拿不到 B 用户的会话/简历。
项目三访问项目二的基础地址由环境变量 `MCP_CLIENT_URL` 控制，默认 `http://127.0.0.1:8002`；
访问项目一 `AUTH_SERVER_URL`，默认 `http://127.0.0.1:8001`；
项目三的库由 `AGENT_DATABASE_URL` 指定，默认 `postgresql://mcp_demo:mcp_demo@127.0.0.1:5432/mcp_demo_agent`。

**错误约定**（沿用项目二风格）：未带令牌/令牌失效 401；项目一/项目二不可达 502；
DeepSeek 调用失败 502 且带 `{"error": "llm_unavailable", ...}`；业务失败 200 + success:false。

### 数据存储与部署（2026-11-27 修订，用户确认）

**数据库**：全部改用 PostgreSQL（镜像 `postgres:17`，由 Docker Compose 管理），Python 驱动用 psycopg 3。

- 两个库：`mcp_demo` 给项目一（users、refresh_tokens、orders、resumes），`mcp_demo_agent` 给项目三（sessions、messages）。
  项目三不碰项目一的库，反过来也一样。
- 连接串走环境变量：项目一 `DATABASE_URL`，项目三 `AGENT_DATABASE_URL`；默认值均指向本机 5432（开发用默认账号密码，可覆盖）。
- 建表仍在应用启动时执行 `CREATE TABLE IF NOT EXISTS`（`init_db`），不引入迁移框架；老库自动补出新表。
- 项目一的 HTTP / MCP 接口与行为不变，只换存储实现；不做 SQLite 历史数据迁移。
- 测试：每个用例在同一个 PostgreSQL 实例上新建一个独立数据库，用例结束即删除；跑测试前先 `docker compose up -d db`。

**部署**：后端仓库根目录的 `docker-compose.yml` 统一管理五个服务：

| 服务 | 内容 | 宿主机端口 |
|---|---|---|
| db | postgres:17，数据放命名卷 | 5432 |
| server | 项目一（gunicorn + mcp_server.wsgi:app，容器内 8000） | 不对外开放 |
| client | 项目二（gunicorn + mcp_client.wsgi:app，容器内 8000） | 不对外开放 |
| agent | 项目三（gunicorn + agent.wsgi:app，容器内 8000） | 不对外开放 |
| web | nginx：托管前端静态产物 + 反向代理（与 vite dev 代理同规则：`/api/auth` → server，其余 `/api` → agent） | 8080 → 80 |

前端镜像由前端仓库自己的 `Dockerfile` + `nginx.conf` 构建，compose 以 `../mcp-demo-frontend` 为构建上下文引用它：
前端仓库可以独立构建，而“一条命令起全套”在后端仓库执行（`docker compose up -d --build`）。
密钥（`DEEPSEEK_API_KEY`、`JWT_SECRET`、数据库密码）放后端仓库的 `.env`（不入库，提供 `.env.example`）。
**nginx 是唯一入口**：浏览器只访问 `http://localhost:8080`，所有 API 请求由 nginx 转发；三个后端服务只在 compose 网络内可达，
不向宿主机开放端口（因此部署形态下不依赖 CORS）。`db` 仅绑定在宿主机 `127.0.0.1:5432`，供本地开发与测试使用。
本地开发方式不变（venv 起三个 Flask 服务 + `npm run dev`），两种方式共用同一个 db 容器。
前端请求一律用相对路径（同源），不写死主机和端口，所以 dev 代理与 nginx 反向代理可以互换。

### 项目四：Vue 前端

**页面**：

1. **登录/注册页**（/login）：用户名+密码，登录拿 token 存 Pinia + localStorage；
   注册调项目一 /api/auth/register。
2. **聊天页**（/chat）：气泡式对话界面，输入框发送，回复追加。纯 chat agent。
   会话 id 存 localStorage，刷新后通过 `GET /api/chat/<session_id>/messages` 恢复历史；
   用户可"新建会话"清空当前对话。
3. **简历页**（/resume）：三栏布局：
   - 左：我的简历列表（来自项目一 list_resumes），可点开加载到中栏。
   - 中：与 resume agent 的对话（同聊天页样式）。
   - 右：Markdown 实时预览。当 agent 回复中包含 ```markdown 代码块或以 `#` 开头的简历正文时，
     右栏实时渲染（用 marked + DOMPurify）。带"复制 Markdown"按钮。
4. **顶栏**：当前用户名、登出。

**技术**：Vue 3 `<script setup>` + Vite + vue-router + Pinia，无 UI 组件库（手写样式，演示级）。
Markdown 渲染用 `marked` + `DOMPurify`（防 XSS）。dev 模式 vite 代理 /api → localhost:8003，
登录/注册请求代理到 8001（在 vite.config.js 里配两个 proxy 规则）。

**鉴权**：所有 /api 请求带 `Authorization: Bearer <token>`；收到 401 统一跳登录页。
token 过期用 refresh token 静默续期（调项目一 /api/auth/refresh）。

### 安全注意

- Markdown 预览必须过 DOMPurify，LLM 输出不可信。
- 项目三不做 CORS 全开：dev 靠 vite 代理，生产建议同源部署（项目三托管前端产物）。
  演示环境用 flask-cors 允许 localhost:5173 即可。
- 简历内容会发送到 DeepSeek 的 API（第三方），README 注明。

## 留给实现者的决定

- agent 会话/消息表结构的具体字段（只要满足"按会话取最近 N 条"即可）。
- chat/resume 的 system prompt 措辞（中文，简历 agent 的 prompt 要说明 Markdown 输出约定）。
- 前端样式的具体视觉设计（简洁演示风即可，不做组件库）。
- 测试 mock DeepSeek 的方式（mock openai SDK 的返回，不发真实请求）。
- vite 代理规则的具体路径匹配（/api/agent → 8003，/api/auth → 8001 之类，实现时定）。
