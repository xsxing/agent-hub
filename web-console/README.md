# Agent Hub 前端

`agent-hub` 仓库里的前端应用（Vue 3 + Vite + Pinia + vue-router），调用同仓库的三个后端服务：
`hub-server/`（Hub Server，MCP 服务端 + 用户认证）、`tool-bridge/`（Tool Bridge，MCP 调用方）、
`agent-runtime/`（Agent Runtime，聊天/简历/知识库 agent）。页面包括统一对话（`/agents/chat`）、
简历工作台、技能、知识库、入库任务中心、反馈回归用例，以及头像菜单里的设置、提示词、观测与用户管理。

## 安装与启动

需要 Node 22+ 与 npm。

```bash
cd web-console
npm install
npm run dev        # http://localhost:5173
npm run build      # 产物输出到 dist/
```

## 与后端联调

前端请求一律使用相对路径（同源），不写死主机和端口：

- **开发时**：由 Vite dev server 代理（规则见 `vite.config.js`）——
  - `/api/auth`、其余 `/api/admin` → `http://127.0.0.1:8001`（Hub Server：认证 + 用户/模型配置管理）
  - `/api/admin/feedback` → `http://127.0.0.1:8003`（Agent Runtime：反馈回归用例导出数据源）
  - `/api/model-config/options` → `http://127.0.0.1:8001`（登录用户可读的模型选项，不含 Key）
  - 其余 `/api` → `http://127.0.0.1:8003`（Agent Runtime 服务，`agent-runtime/`，聊天/简历/知识库接口）
- **部署时**：由仓库根 `gateway/` 的 nginx 按相同规则反向代理（见
  `gateway/nginx/default.conf.template`，由 `gateway/Dockerfile` 构建）。Web Console 不再自带
  Dockerfile/nginx；Vite dev proxy 只用于本地开发。含明文 Key 的
  `/api/model-config/current` 只在后端内部链路使用，不从浏览器入口暴露。

后端服务在同仓库的三个子项目里，启动命令见仓库根 [README 的快速开始](../README.md#快速开始)（8001 / 8002 / 8003）；
8003 的模型 Key 可在 `/settings` 页面配置，也可用 `DEEPSEEK_API_KEY` 回退。
三个后端服务全部就绪后，`npm run dev` 即可完整联调。

## 部署（gateway）

Web Console 只提供源码与 Vite 配置，不再产出自己的 nginx/Docker 镜像。部署由仓库根
`gateway/` 负责：多阶段构建（Node 构建 `web-console/` → nginx runtime），gateway 同时
托管静态资源/SPA 和 `/api` 反向代理，是整套应用的唯一入口。

```bash
# 在仓库根构建 gateway
docker build -f gateway/Dockerfile -t agent-hub-gateway:local .

# 或在 deploy/ 下用 compose（会构建 gateway 并启动）
cd deploy && docker compose up -d --build gateway
```

gateway 上游由 compose 注入：

- `UPSTREAM_HUB_SERVER`：Hub Server 认证服务地址，例如 `http://hub-server:8000`；
- `UPSTREAM_AGENT_RUNTIME`：Agent Runtime 服务地址，例如 `http://agent-runtime:8000`。

gateway 的请求体上限 25m、代理超时 300s；后端不向宿主机开放端口，部署形态下前后端同源，
不依赖 CORS。

## 会话用量与缓存面板

- `/agents/chat` 与 `/resume` 在上下文面板下方展示「用量」面板；默认一行摘要显示输入/输出
  token 与缓存命中率，点击「详情」展开总 token、缓存命中/未命中/写入 token、耗时、模型调用
  次数、运行数与缓存重置原因。
- 面板无需刷新入口；数据来自 `GET /api/agents/<name>/chat/<sid>/usage`，会在会话加载、运行
  完成、审批决策与 checkpoint 恢复后自动刷新；流式运行期间每次模型调用后还会通过 `usage`
  SSE 事件实时更新。
- 供应商未上报缓存字段时显示「未上报」，不显示伪造的 0%；没有运行数据时显示「暂无用量」，
  接口失败时显示可读错误，聊天输入与历史不受影响。

## 知识库与入库任务中心

- `/knowledge`：知识库列表/创建；详情抽屉支持多选文件，并提供直接检索：输入查询（可选 `top_k`）
  调用 `POST /api/knowledge/search`，按相似度展示文件名、相似度、标题路径与片段正文；无命中提示
  “没有找到相关片段”，embedding 未配置/不可用时提示可重试。上传走异步入库
  `POST /api/knowledge/bases/<id>/documents/jobs`（multipart 字段 `files`），成功后提示任务数并
  提供“查看任务”入口；文档列表显示 `queued/ingesting/ready/failed/cancelled`。
- `/knowledge/tasks`：任务中心，支持状态/知识库/文件名筛选、分页、进度/错误/尝试次数、
  3 秒轮询（页面隐藏暂停）、单条/批量重试与取消、跳回对应知识库。
- 同步单文件端点仍保留，但页面不再等待解析/embedding；embedding 未配置时任务会失败并显示原因，
  平台其他功能不受影响。

## 聊天 / 简历会话的知识库与技能

- 对话页（`/agents/chat`）输入框上方、简历工作台（`/resume`）中栏标题旁提供「知识库」「技能」两个多选
  按钮；选中项随下一次发送以 `kb_ids` / `skill_ids` 提交，并按会话保存。重新打开会话时从
  `GET /api/agents/<chat|resume>/chat/<sid>/resources` 恢复；不选择时发送空数组，清除该会话的
  资源绑定，行为与原来一致。
- 输入框开头（允许前导空白）输入 `/` 弹出当前可用技能菜单，可继续输入过滤；选中后技能加入
  当前会话选择，发送时剥离 `/skill-name` 前缀并携带对应 `skill_ids`。用户消息气泡与历史通过
  `display_message` 保留原始 `/skill-name` 调用（渲染为技能 chip），模型仍只接收正文；未知的
  `/xxx` 按普通文本发送；只有 `/skill-name` 而没有正文时提示“请在技能后输入问题”且不发送。
  多个技能请用「技能」多选面板（`/` 一次只添加一个）。

## 聊天 / 简历会话的联网搜索

- 对话页与简历页标题旁提供「联网搜索」开关（`components/WebSearchToggle.vue`），**默认关闭**；
  状态随会话保存，重新打开会话时从同一资源接口的 `web_search` 字段恢复。
- 当 `capabilities.web_search_providers` 有两个可选 provider 时，旁边显示「搜索源」下拉
  （`components/WebSearchProviderSelect.vue`）：自动 / DeepSeek / Tavily。DeepSeek 模型默认仍用
  DeepSeek，但可以在单个会话里切到 Tavily；选择写入 `web_search_provider` 并随会话保存。
- 发送时携带 `web_search: true|false`；已有会话切换开关会立即 PATCH
  `/api/agents/<chat|resume>/chat/<sid>/resources`，失败时回滚并显示可读错误。
- 入口只在 `GET /api/agents` 返回的 `capabilities.web_search` 为 `true` 时渲染：
  DeepSeek 对话模型默认可用；GLM/custom 需要后端配置 Tavily Key。
- 开启后模型可调用 `web_search` / `read_url`，回答应带 Markdown 来源链接；搜索失败只显示工具错误，
  不阻塞普通对话。

## 跨会话消息级引用与预览

- 输入 `@` 打开引用选择器，切到「会话」后选中目标会话，再选择「引用最近对话」或「自定义选择历史消息」；自定义模式会懒加载目标会话历史，支持勾选单条、多条或连续区间。
- 草稿中的 `@session:<id>` 变化时调用 `POST /api/agents/<name>/chat/session-refs/preview`，发送前在输入框上方展示引用消息、字符数、预计 Token 与截断标记；预览与发送使用同一套解析裁剪参数。
- 自定义选择通过请求字段 `session_ref_messages: {sessionId: [messageId]}` 提交；用户消息持久化实际引用内容快照，`MessageBubble` 对用户消息渲染「查看引用内容」可展开快照，源会话后续变化不影响已发送内容。
- 历史消息操作区提供「引用到新会话 / 引用到已有会话」：新会话会清空当前页并预置 `@session:<origin>` 与消息选择；已有会话通过 `QuoteTargetDialog` 选择目标会话，跳转 URL 携带一次性 `quote_session` / `quote_message` 查询参数并在目标会话加载后预置引用与预览。

## 流式输出滚动与运行中补充要求

- `useStickyScroll` 同时服务 `/agents/chat` 与 `/resume`：停在底部时跟随流式内容；主动上翻后暂停并显示右下角「↓ 回到最新」；点击或手动滚回底部恢复跟随；切换会话重置为贴底。
- 执行期间输入框保持可用、发送按钮变为「补充要求」；提交调用 `POST /api/agents/<name>/chat/<sid>/runs/<run_id>/steering`，界面显示「已收到，等当前步骤结束」与「撤回」，不触发普通消息发送。
- `useConversation` 从 `meta` 事件记录 `runId`，并把 `steering_applied` 等事件通过 `onSteeringEvent` 回调给页面；时间线展示「从第 N 步起已加入补充要求」，运行结束前未生效的补充要求显示「未应用」并提供「作为下一条消息发送」。
- 会话加载时调用 `GET /api/agents/<name>/chat/<sid>/steerings` 恢复历史补充要求记录，刷新后仍可看到生效步骤与未应用状态。

## 知识库「有答案时提醒我」

- 助手消息旁提供 `AnswerWatchControl`：未关注时可点击「有答案时提醒我」，编辑完整问题并选择当前会话已绑定的知识库（未绑定知识库时提示先绑定），可随时取消。
- 关注通过 `PUT /api/agents/<name>/chat/<sid>/messages/<mid>/answer-watches` 创建/更新，`DELETE` 取消；会话加载时从 `GET .../answer-watches` 恢复各消息状态。
- 状态为 `notified` 时在原回答旁展示依据卡片（文档、章节路径、原文摘录），支持「查看原文」展开来源内容与「根据新资料重新回答」；点击后者会把问题与新依据摘要作为下一条消息发送。

## 反馈回归用例（管理员）

- 路由 `/feedback-regression`（头像菜单「反馈回归用例」，`meta.admin` 守卫）：调用 `GET /api/admin/feedback/export?rating=down` 列出点踩反馈。
- 左侧反馈列表，右侧可勾选保留的对话上下文、查看旧回答；填写参考答案，选择「完全相等 / 包含 / 正则匹配」，并在规则内容非空时作为规则值（`contains` 为子串匹配、`regex` 使用正则搜索），否则完全相等/包含默认使用参考答案。
- 页面实时在本地计算旧回答与参考答案两列结果，不请求模型；旧回答也通过时提示「规则太宽」，参考答案未通过时提示检查规则，只有「旧回答失败且参考答案通过」才启用「导出 JSONL」。
- 导出内容替换 `expected` 为所选规则对象，只保留选中上下文到 `input.messages`，并把 `reference_answer` / `regression_rule` 写入 `metadata`；旧回答与参考答案不进入模型输入。

## 工作区侧栏与会话 / 文件

`/agents/chat`（统一对话页）与 `/resume` 共用左侧工作区壳层（`components/WorkspaceSidebar.vue`），
状态集中在 Pinia `stores/workspace.js`，接口封装在 `api/workspaces.js`：

- **工作区切换**：下拉列出当前用户的工作区，默认工作区带“（默认）”标识；切换后只展示该工作区的
  会话与文件。可新建、重命名；当前选择写入 `localStorage`（`agent_runtime_workspace_id`）并同步到
  URL query。
- **会话列表 / 新建 / 移动 / 改名**：按 `updated_at` 倒序列出当前工作区的 chat / resume / 通用 agent
  会话（agent 标识、标题、更新时间）；标题优先展示已存的 AI 标题，缺失时回退首条用户消息；
  「新建会话」只清空当前对话，首次发送时携带 `workspace_id`；「移动」通过 `MoveSessionDialog.vue`
  选择目标工作区，成功后从原列表消失并出现在目标工作区；每个会话项在悬停动作区（触屏常显）提供
  「改名」，打开 `SessionRenameDialog.vue`。
- **工作区文件抽屉**（`WorkspaceFilesDrawer.vue`）：面包屑与目录列表（目录在前）、多文件上传
  （按钮/拖拽）、下载、删除；删除文件或非空目录需要二次确认；显示配额用量与可读的
  `workspace_quota_exceeded` / 路径错误。文件浏览不依赖工作区工具开关。
- **删除工作区**（`WorkspaceDeleteDialog.vue`）：非默认工作区才提供删除入口；弹窗展示将删除的
  会话数与文件数，并**要求输入工作区名称**才能启用删除；名称不一致时按钮保持禁用。默认工作区
  不提供可用删除入口并说明原因；删除成功后从侧栏移除并切换到默认工作区。
- **URL 状态**：`?workspace=<id>&session=<id>` 为可分享/可刷新恢复的状态；无 query 时依次回退
  `localStorage` 中的工作区、默认工作区。**不再读写旧 localStorage 会话键**
  （`agent_runtime_chat_session` / `agent_runtime_resume_session`），会话只通过 URL query 与
  workspace store 恢复；打开属于其他工作区的会话时自动切换工作区。
- **降级**：工作区或会话列表加载失败时侧栏显示错误与重试；主聊天区保留已加载内容；
  选中的工作区不存在时回退默认工作区。

## 会话标题与自动压缩

- **会话标题**：首轮成功发送后，Agent Runtime 使用当前生效模型根据首条用户消息与助手回复生成
  短标题（默认 ≤30 字符，可由 `AGENT_SESSION_TITLE_*` 调整）。侧栏会话项与对话页头部标题展示该标题；
  对话页标题取自当前工作区会话列表，缺失时为「聊天」。生成失败/超时或旧会话无标题时回退首条用户
  消息，不影响正常对话。
- **改名**：会话项悬停动作区（触屏常显）的「改名」打开 `SessionRenameDialog.vue`，预填当前标题；
  标题按纯文本渲染，trim 后需为 1..80 字符。保存成功后侧栏与当前聊天标题立即更新；失败显示可读错误，
  原标题保持不变。
- **自动压缩**：上下文面板展示「自动压缩」状态、占用比例/阈值与可折叠的结构化摘要；压缩只在达到
  阈值后的下一次模型调用前自动执行，面板不提供手动压缩按钮，也没有手动压缩接口；`GET
  /api/agents/<name>/chat/<sid>/context` 仍用于读取占用与摘要。

## 思考过程（推理模型）

- 当模型返回 `reasoning` 时，`/agents/chat` 与 `/resume` 的助手气泡会在正文上方展示可折叠的
  「思考过程」区块（`components/ThinkingBlock.vue`）。
- 流式运行中且正文尚未开始时默认展开，并随 `reasoning` 事件增量更新；正文开始或运行结束后
  自动收起。用户可随时手动展开/收起，手动选择不会被后续流式事件覆盖。
- 思考内容与正文一样经 `MarkdownView`（marked + DOMPurify）消毒后渲染；没有思考内容时不渲染
  该区块，用户消息不受影响。
- 重新打开会话时从 `/messages` 的 `reasoning` 字段恢复；取消运行时已收到的思考内容会像部分
  正文一样保留。
- 需要选择会返回思考内容的推理模型（例如 `deepseek-reasoner`）。普通模型不返回 `reasoning`，
  界面与原有行为一致。

## 认证与令牌管理

- 登录态（access token / refresh token / 用户信息）持久化在 `localStorage`，key 为 `hub_server_auth`。
- 所有请求经 `src/api.js` 的 `request(path, { method, body, auth })` 发出：默认带
  `Authorization: Bearer <accessToken>`；遇 401 时用 refresh token 刷新一次并重放原请求。
- refresh token 一次一换，并发的多个 401 共享同一次刷新（单飞 promise）。
- 刷新失败或重放仍 401：清空登录态并跳转 `/login`（不会循环）。
- 登出会清除登录态；会话不存 localStorage，工作区与会话只来自 URL query + workspace store，
  换账号后不会恢复上一个用户的会话。

## 管理员页面与会话模型切换

- `/settings`（管理员）：全局模型配置（供应商下拉 / Base URL / API Key（只写不读、脱敏占位）/
  模型下拉 / 思考等级）。选 DeepSeek/GLM 时地址自动带出且只读，选自定义可编辑；
  "测试连接并拉取模型"在填写 Key 后才可用，`/models` 不可用时提示"使用内置模型清单"；
  上下文窗口由 `/models` 的 `context_window` 自动获取并只读展示（取不到按预设兜底），无需手填；
  换供应商后必须重填 Key；GLM 不显示思考等级。保存后所有会话立即生效。
  截图位：`docs/screenshots/settings.png`（待补）。
- `/users`（管理员）：用户列表、角色切换、删除（confirm）；不能改/删自己，至少保留一个管理员。
  截图位：`docs/screenshots/users.png`（待补）。
- 对话页 / 简历页头部：全局配置已保存时显示"模型 / 思考"下拉。改动只写当前会话的覆盖
  （`PATCH .../model-config`），其他会话与全局配置不受影响；"新建会话"回到全局值。
  拉取到的完整模型列表存 Pinia（`stores/model.js`），刷新后回落到 `/api/model-config/options`
  的已配置模型。全局供应商不支持思考等级（如 GLM）时只显示模型选择。
- 供应商预设来自 `GET /api/model-config/providers`；选预设自动带出 base_url，切换供应商后
  必须重新填写 Key（前端会拦截，后端也会 400）。
- `/feedback-regression`（管理员）：反馈回归用例整理页，详见上文「反馈回归用例（管理员）」。
- 顶栏主航只保留对话 / 简历工作台 / 技能 / 知识库；「记忆」、管理员「模型配置 / 提示词版本 / 观测与用量 / 用户管理 / 反馈回归用例」与「退出登录」收进头像下拉菜单。菜单按 `user.role === "admin"` 显示管理项，路由守卫 `meta.admin` 继续拦截非管理员。

## 手动验收清单

### 建议动作按钮（[开发]/[部署] 均可）

- [ ] 生成简历后，对话区输入框上方出现按钮：`保存这份简历`、`换一种排版风格`，以及至多一个润色建议（`优化工作经历描述` / `补充量化成果` / `精简到一页`）。
- [ ] 点击 `保存这份简历`：消息自动发出并得到回复；按钮消失，替换为 `生成求职信` / `针对某公司定制`；左栏列表同步出现新简历。
- [ ] 按钮出现后手工输入任意消息发送：按钮消失，不与新消息混淆。
- [ ] 普通问答（无简历正文、未保存）：不出现按钮。
- [ ] 点击按钮与手工输入等效：用户气泡、回复、会话历史（刷新后）一致。


人工验收时按组勾选。每组标注了适用的形态：
**[开发]** 指本机开发形态（三个后端按上文启动在 8001 / 8002 / 8003，`npm run dev` 后打开
`http://localhost:5173`）；**[部署]** 指 Compose 部署形态（`deploy/` 下 `docker compose up -d --build`
后打开 `http://localhost:8080`）。两种形态的代理规则一致，除特别说明外任选其一即可。

基本冒烟（任一形态）：

- [ ] 打开站点后未登录自动跳转 `/login`
- [ ] 注册新用户 → 自动登录 → 跳转 `/agents/chat`
- [ ] 刷新页面后仍保持登录（token 持久化生效）
- [ ] 登出后回到 `/login`，再刷新仍保持登出

### 管理员：/settings、/users、/feedback-regression 与会话切换

- [ ] 点击头像出现下拉菜单：管理员看到「记忆 / 模型配置 / 提示词版本 / 观测与用量 / 用户管理 / 反馈回归用例 / 退出登录」，普通用户看不到管理项；直接访问 `/settings` 被送回 `/agents/chat`
- [ ] `/settings`：Key 为空时"测试连接"禁用；填正确 Key 后拉取到模型，下拉可选
- [ ] `/settings`：错误 Key 显示中文错误，模型列表不更新
- [ ] `/settings`：保存后提示成功；刷新页面 Key 只显示脱敏值（前 4 位 + `****`）
- [ ] `/settings`：选 DeepSeek/GLM 时地址自动带出且只读；切到自定义后可编辑
- [ ] `/settings`：换供应商后不填新 Key 保存会被拦；GLM 下不显示思考等级
- [ ] 聊天/简历页：全局为 GLM 时只显示模型切换，不显示思考等级
- [ ] `/users`：改角色/删除有确认与错误回显；不能操作自己
- [ ] 聊天：发出第一条消息后可切换模型/思考；该会话后续调用使用新值，其他会话不受影响
- [ ] 聊天：新建会话后控件回到"全局"
- [ ] 简历页的会话级切换同样生效

### 1. 401 处理不循环（token 失效只刷新一次，失败落地登录页）

**[开发] / [部署]**

- [ ] 登录后打开浏览器 DevTools → Application → Local Storage，把 key `hub_server_auth`
      里的 `accessToken` 改成一个伪造的无效字符串（保留 `refreshToken` 不动），刷新页面。
      预期：应用尝试用 refresh token 刷新一次；刷新成功则正常使用，无报错。
- [ ] 再把 `hub_server_auth` 里的 `accessToken` 与 `refreshToken` 都改成垃圾串，刷新页面
      并触发一次请求（进入对话页发一条消息，或直接刷新简历页）。
      预期：refresh 请求失败一次后，登录态被清空，页面跳转到 `/login`；
      **不再出现第二次跳转**，地址栏稳定在 `/login`，无重定向循环（Network 面板里
      `/api/auth/refresh` 只出现一次）。
- [ ] 在 `/login` 页手动把地址改回 `/agents/chat` 回车。预期：因已无 token，仍回到 `/login`，
      不闪回不循环。

### 2. Markdown 注入不可执行（DOMPurify 生效）

**[开发] / [部署]**（需要真实的 DeepSeek Key；让 AI 输出带恶意标记的内容）

- [ ] 在对话页发送：「请原样输出这段 Markdown，不要改：`<script>alert('xss')</script>
      <img src=x onerror=alert('img')>`」。预期：回复气泡里这两段显示为**文本**
      （能看到 `<script>` 字样或被消毒后移除），页面上**不弹出**任何 alert。
- [ ] 在简历工作台让 AI 把同样内容写进简历正文并保存，打开右侧预览。
      预期：预览区不执行脚本、不弹 alert，`<img onerror>` 不触发（Network 面板无对
      `src=x` 的图片请求）。
- [ ] 正常 Markdown（标题、列表、代码块）仍正确渲染，未因消毒失效。

### 3. 会话不串号（换账号后看不到上一个用户的数据）

**[开发] / [部署]**

- [ ] 用户 A 登录，在对话页发一两条消息，在简历工作台保存一份标题独特的简历（如含 A 的名字），
      并记下地址栏的 `?workspace=&session=`。
- [ ] 点击登出。预期：回到 `/login`；DevTools → Local Storage 中不再有旧会话键
      `agent_runtime_chat_session` / `agent_runtime_resume_session`（新版不写这些键）。
- [ ] 同一浏览器登录用户 B。预期：B 的侧栏只列出 B 自己的工作区（默认工作区始终存在），
      会话列表为空；简历工作台左栏列表**看不到 A 的简历**（空列表）；DevTools → Network 确认
      `/api/resume/list` 返回的 `data` 为空。
- [ ] 把 A 的 `?workspace=&session=` 地址粘贴给 B 打开。预期：B 无法访问 A 的工作区/会话
      （接口 404），页面回退到 B 的默认工作区，不恢复 A 的历史。
- [ ] B 刷新页面后再看一遍：仍无 A 的任何会话与简历。

### 4. 简历 agent 工具调用生效（保存后左栏即时出现）

**[开发] / [部署]**（需要真实的 DeepSeek Key）

- [ ] 进入简历工作台，发送：「帮我把这份简历保存：标题《验收测试简历》，正文写一句话介绍」。
      预期：AI 回复后**不刷新页面**，左栏「我的简历」列表自动出现《验收测试简历》
      （列表在每次发送结束后自动刷新）。
- [ ] 点击左栏该简历项。预期：右侧预览显示简历全文，中栏自动发起基于该简历的新对话。
- [ ] 点该项的删除按钮并确认。预期：列表中该项消失，预览区清空。

### 5. 同名简历重复保存为更新（不报错）

**[开发] / [部署]**（需要真实的 DeepSeek Key）

- [ ] 在简历工作台先后两次让 AI 保存**同名**简历：第一次「保存简历，标题《测试简历》，
      内容写：第一版」；第二次「把《测试简历》更新为：第二版内容」。
      预期：两次都成功回复，无 500、无错误提示。
- [ ] 左栏列表中《测试简历》**只有一条**（不出现重复项）；打开它确认正文已是第二版。
- [ ] 可选核对：DevTools → Network 中第二次保存走的仍是 `save_resume` 工具调用，
      响应 200。

### 6. 简历页在手机宽度下单列堆叠（无横向滚动）

**[开发] / [部署]**

- [ ] DevTools → 切换设备工具栏（Ctrl+Shift+M），选 iPhone SE（375 px）或手动设宽度 375，
      打开简历工作台。预期：三栏（简历列表 / 对话 / 预览）纵向堆叠为一列，
      顺序为列表（横向条）→ 对话 → 预览；页面**无横向滚动条**，无内容被截断。
- [ ] 同宽度下检查对话页与登录页：同样单列布局、无横向滚动。
- [ ] 恢复桌面宽度（>960 px）：简历工作台恢复三栏并排。

### 7. 中文输入法按 Enter 选词不误发送

**[开发] / [部署]**（需要在系统里启用中文输入法）

- [ ] 对话页输入框切到中文输入法，键入 `nihao`，候选词未确认前按 Enter 选词。
      预期：**消息不发送**，输入框内容变为「你好」，可以继续输入。
- [ ] 继续输入一句完整的话，再按 Enter。预期：此时消息正常发送。
- [ ] 简历工作台的输入框重复上面两步，行为一致。
- [ ] 顺带验证 Shift+Enter 是换行不是发送。
