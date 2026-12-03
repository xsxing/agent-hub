# 受控图片资产（聊天 + 简历）设计

日期：2026-12-03
状态：待用户批准
范围：A 阶段（受控图片资产）；B（外部图片代理）、C（结构化简历 + 模板）在后续阶段展开。

## 1. 意图与背景

现在 LLM 输出中的图片会被前端 DOMPurify 全部移除（`web-console/src/markdown.js` 的
`FORBID_TAGS` 包含 `img`），简历正文也只按 Markdown 文本排版。用户希望：

1. **聊天**里能显示 agent 在工作区生成/保存的图片（例如用代码生成的图表、用户上传到工作区的图片）；
2. **简历**能放照片/作品图，并保持可控的排版；
3. 不放开任意 `<img>`、`data:`、`<style>`、表单，保持现有安全边界。

按市面主流做法，图片不是“任意 URL 直接渲染”，而是**受控资产**：用户上传或 agent 生成的文件，
通过带鉴权/签名的受控 URL 读取；外部 URL 只允许走服务端代理（B 阶段）。

## 2. 目标与非目标

**目标**

- assistant Markdown 中受控引用的图片可渲染：`workspace:/path`（当前工作区文件）和
  `asset://<id>`（用户资产）。
- 简历工作台支持上传照片，并在预览中显示；作品图可通过 `asset://` 引用。
- 图片读取使用短时签名 URL，`<img>` 不需要携带 Bearer；按用户/资源校验。
- 只允许 png / jpeg / webp / gif；SVG、HTML、外部 URL、`data:` 继续禁止。
- agent 能在工作区生成图片（sandbox 增加 Pillow），并在回复里引用。
- 现有 DOMPurify 消毒流程保留；只在渲染前把受控引用替换为受控 URL。

**非目标（A 阶段不做）**

- 不接入文生图模型（DALL·E 类）；“模型生成的图片”指 agent 在工作区生成/保存的文件。
- 不代理外部图片（B 阶段）。
- 不做结构化简历、模板引擎、任意 HTML/CSS（C 阶段）。
- 不做聊天图片输入/视觉理解（DeepSeek 文本模型）。
- 不支持 SVG；后续如需要，单独做服务端消毒或隔离渲染。

## 3. 现状与约束

- `web-console/src/markdown.js` 是唯一 Markdown 渲染入口，同步 `marked + DOMPurify`，
  `FORBID_TAGS` 含 `img/form/style/iframe/...`。
- `MessageBubble.vue`（聊天）与 `ResumePreview.vue`（简历）都用 `renderMarkdown`。
- 工作区文件在 agent-runtime 的磁盘上：`<workspace_root>/<user_id>/workspaces/<workspace_id>`；
  下载接口强制 `application/octet-stream` 且需要 Bearer（`agent_runtime/app.py`）。
- 简历存在 hub-server 的 `resumes.content`，是 Markdown 文本；没有附件/资源模型。
- 聊天消息是纯文本；用户消息不走 `v-html`。
- 认证是 JWT Bearer（localStorage），所以 `<img src>` 不能直接带 Authorization 头。
- sandbox 执行容器基于 `python:3.14-slim`，只装了 shell 工具；没有 Pillow/matplotlib，
  目前 agent 无法生成栅格图片。

## 4. 方案选择

考虑过三种：

- **A. 受控资产 + 短时签名 URL（采用）**：工作区文件和用户资产由 agent-runtime 统一签名/读取；
  前端只放行受控引用。安全、实现量适中，和 ChatGPT/Claude 的附件/产物思路一致。
- **B. 鉴权 fetch + blob URL**：前端用 Bearer 拉取图片再 `URL.createObjectURL`。不用签名，
  但所有 Markdown 渲染变成异步，缓存/内存管理复杂，图片也不能被浏览器直接缓存。
- **C. Cookie 图片接口**：当前认证是 Bearer/localStorage，不适用。

选 A：签名 URL 是市面常用做法，`<img>` 可直接加载，缓存友好；短 TTL + HMAC + 资源校验
控制泄露风险。

## 5. 详细设计

### 5.1 引用语法

聊天 assistant 消息识别两种图片引用；简历 Markdown 只识别 `asset://`（简历与工作区无关，
避免保存后换工作区导致路径失效）：

```markdown
![月度销售图](workspace:/charts/monthly-sales.png)   <!-- 仅聊天 -->
![我的照片](asset://3f2a...)                          <!-- 聊天/简历 -->
```

- `workspace:` 后是工作区根目录下的相对路径；只允许当前会话/工作区内的普通文件。
- `asset://` 后是用户资产 id（UUID）。
- 其他 `src`（`http:`, `https:`, `data:`, `blob:`, 相对路径）一律不渲染，保留 alt 文本。
- 用户消息仍是纯文本，不做 Markdown 渲染。

### 5.2 资产存储

统一放在 **agent-runtime**（它已经负责工作区文件和图片读取）：

- 新表 `user_assets`（`agent_runtime` 库）：
  - `id`（UUID，主键）
  - `user_id`（int，索引）
  - `filename`、`mime`、`size`
  - `content`（LargeBinary；单文件上限 2 MiB）
  - `created_at`
- 工作区图片不建表，继续存在磁盘上。
- 简历照片只存 `photo_asset_id`（见 5.5），不复制字节到 hub-server。

### 5.3 接口

所有接口在 agent-runtime，gateway 的 `/api` 默认路由即可，不需要新增 nginx 规则。

**上传用户资产**

```
POST /api/assets            (Bearer)
multipart: file
→ {id, mime, size, created_at}
```

- 仅允许 png/jpeg/webp/gif；按文件头 magic bytes 判断，不只看扩展名。
- 单文件 ≤ 2 MiB；失败返回 400/413。
- 每用户配额 `AGENT_ASSET_MAX_COUNT`（默认 50 个）、`AGENT_ASSET_MAX_BYTES`（默认 50 MiB）。
- 保存原始字节；EXIF 清理列为后续硬化项（需要 Pillow 显式依赖）。

**删除用户资产**

```
DELETE /api/assets/{id}     (Bearer)
```

- 只允许删除自己的资产；被简历照片或 Markdown 引用时不做级联，引用方显示 alt/占位。
- A 阶段不做媒体库/列表复用：“插入图片”是上传并插入；如需复用已有资产，后续再加
  `GET /api/assets` 和选择器。

**批量签名**

```
POST /api/assets/sign       (Bearer)
{
  "workspace_id": "<uuid>",         // workspace: 引用必填
  "refs": ["workspace:/charts/a.png", "asset://<uuid>"]
}
→ {
  "items": [
    {"ref": "...", "url": "/api/assets/<token>", "expires_at": "..."}
  ]
}
```

- 校验用户拥有该 workspace / asset；工作区路径必须是普通文件、非符号链接、位于根内。
- 图片类型/大小校验；非图片或越权返回该条 `error`，不影响其他条目。
- 单次最多 50 条。

**签名读取**

```
GET /api/assets/<token>     (无需 Bearer)
```

- token = base64url(payload) + "." + HMAC-SHA256(base64url(payload), key)。
- payload：`{v:1, kind:"workspace"|"asset", uid, wid?, path?|aid?, exp}`。
- 校验签名（constant-time）、过期、资源归属；失败 403/404，不泄露内部细节。
- 响应：正确的 `Content-Type`（由 magic bytes 得出）、`Content-Disposition: inline`、
  `X-Content-Type-Options: nosniff`、`Cache-Control: private, max-age=300`。
- 工作区文件用 `FileResponse`；用户资产用内存 `Response`。

**签名密钥**

- 新配置 `AGENT_ASSET_SIGNING_KEY`；为空时用 `JWT_SECRET` 派生（与审批 token key 同样的
  模式，但使用不同的 context 字符串），保证 dev 开箱可用、生产可独立轮换。
- `AGENT_ASSET_URL_TTL` 默认 600 秒；上限 1 小时。

### 5.4 工作区图片

- 路径校验复用 `workspace.py` 的 `resolve_relative`：拒绝绝对路径、`..`、指向根外的符号链接。
- 读取前确认是普通文件、大小 ≤ `AGENT_IMAGE_MAX_BYTES`（默认 5 MiB）、magic bytes 是允许的图片。
- 工作区上传仍受 `AGENT_MAX_FILE_BYTES`（默认 1 MiB）限制；agent 生成的小图通常够用。
  用户照片走 `/api/assets`（2 MiB），不受工作区配额影响。
- 工作区删除后，已签发的 URL 在 TTL 内请求会 404；前端显示 alt 文本/占位，不重试。

### 5.5 简历照片

- hub-server `resumes` 增加可空列 `photo_asset_id`（字符串；迁移新增，旧数据为 NULL）。
- **`save_resume` 的签名和行为不变**（仍只接收 `title` / `content`）。checkpoint 恢复
  （`checkpoints/resume_snapshot.py`）按标题调用 `save_resume`，upsert 只更新
  `content` / `updated_at`，因此不会清空 `photo_asset_id`。
- 照片单独设置，不通过 LLM 工具：
  - hub-server 增加内部路由 `PATCH /internal/resumes/{id}/photo`（Bearer，仅 compose 网络内，
    gateway 不代理）。body `{"asset_id": "<uuid>"}`；**空字符串表示清空**。
  - agent-runtime 增加 `POST /api/resume/{id}/photo`（Bearer），先校验 asset 属于当前用户，
    再转发到 hub-server 内部路由。
  - 不把 `set_resume_photo` 注册成 MCP `@tool`，避免它出现在 general/planning 等 agent 的
    自动发现工具列表里。
- 资产生命周期：替换/清空照片**不自动删除**旧 asset（可能被 Markdown 复用）；用户可显式调
  `DELETE /api/assets/{id}`；配额兜底（50 个 / 50 MiB）。被引用资产删除后，引用方显示 alt/占位。
- 前端简历工作台（**保存后自动关联**）：
  - 状态：`currentResumeId`（已打开或刚保存的简历 id）、`pendingPhotoAssetId`（已上传、
    尚未写入简历的照片）、`lastEventId`（事件轮询游标）。
  - 打开左侧已保存简历 → `currentResumeId` 已知；上传照片后立即
    调 `POST /api/assets` → `POST /api/resume/{id}/photo`。
  - 聊天里新生成草稿 → 上传照片先调 `POST /api/assets`，把 id 放进 `pendingPhotoAssetId`，
    预览先用签名 URL 显示本地照片；此时还没有 resume id。
  - 每次 run 完成（含审批恢复）后，`useConversation` 增加 `onRunCompleted` 回调；
    `ResumeView` 用 `GET /api/agents/resume/chat/{sid}/events?after_id=lastEventId` 拉增量事件，
    找到 `tool_result` 中 `tool_name="save_resume"`、`ok=true`、`meta.data.id` 的最新一条，
    设为 `currentResumeId`；若 `pendingPhotoAssetId` 存在，自动
    `POST /api/resume/{currentResumeId}/photo` 并清空 pending。
  - 用户在新的草稿/新会话开始（`startNew`）时清空 `currentResumeId` / `pendingPhotoAssetId` /
    `lastEventId`；照片只在保存后持久化，刷新页面未保存的草稿照片会丢失（可接受）。
  - 预览时用 `photo_asset_id` 请求签名 URL，在简历头部单独渲染照片（不走 Markdown）。
  - 作品图在 Markdown 中用 `asset://<id>` 引用；UI 提供“插入图片”把引用写进输入框
    （A 阶段是上传并插入，不做已有资产选择器）。
- 旧简历 `photo_asset_id` 为空时，预览不显示照片区域。

### 5.6 前端渲染

- 新增纯函数模块 `web-console/src/trustedImages.js`：
  - `extractImageRefs(text)` → `workspace:` / `asset://` 引用列表。
  - `rewriteRefs(text, urlMap)` → 把引用替换为签名 URL；未知/失败引用替换为 alt 文本。
- 新增 `MarkdownView.vue`（异步）：
  1. 提取引用；
  2. 调 `POST /api/assets/sign`（带 workspace_id）；
  3. 替换为签名 URL；
  4. `marked.parse`；
  5. `DOMPurify.sanitize`，`FORBID_TAGS` 去掉 `img`，保留其余；
  6. `afterSanitizeAttributes` 钩子：只允许 `src` 匹配 `^/api/assets/[A-Za-z0-9._-]+$` 的 `<img>`，
     设置 `loading=lazy`、`decoding=async`、`referrerpolicy=no-referrer`；其他 `img` 直接移除。
- 组件接入：
  - `MessageBubble.vue` 改用 `MarkdownView`（传 session 的 workspace_id）。
  - `ResumePreview.vue` 改用 `MarkdownView`，只解析 `asset://`（不传 workspace_id）；
    照片用单独的 `<img>`（签名 URL）。
- 签名 URL 在内存中按 `workspace_id + ref` 缓存到 `expires_at - 30s`，避免每次重渲染都签名。
- 签名失败时降级为纯文本 + alt，不影响消息显示。
- 用户消息保持纯文本 `pre-wrap`。
- 增加 `Referrer-Policy: no-referrer`（gateway/nginx HTML 响应），避免签名 URL 通过外链泄露。

### 5.7 Prompt 调整

- `framework/presets/chat.py`（`/agents/chat` 默认页面；`workspace_tools=True`）和
  `framework/presets/general.py`：
  - “保存到工作区的图片可用 `![说明](workspace:/相对路径)` 引用；不要输出外部图片 URL、data URI
    或 HTML `<img>` 标签；图片不存在时不要编造路径。”
- `framework/presets/resume.py`：
  - “如需引用已上传的作品图，使用 `asset://<id>`；不要编造 asset id；照片由工作台单独设置。”
- `planner` / `executor` 等编排 agent 不额外加图片指令（沿用 general 的行为即可）。

### 5.8 sandbox 生成图片能力

- 在 `sandbox` 项目的依赖中加入 `pillow`，重新生成 `sandbox/requirements.txt`。
- 这样 agent 可以通过工作区 Terminal 运行 Python，用 Pillow 生成 PNG（图表、简单示意图），
  再用 `workspace:/...` 引用。
- matplotlib 暂不加入（体积大、图表样式不可控）；需要时后续评估。

### 5.9 安全边界

- 签名 URL：HMAC、短 TTL、constant-time 比较；payload 含用户/资源范围；服务端再次校验归属。
- 路径：复用工作区路径校验，禁止绝对路径、`..`、越界符号链接；只服务普通文件。
- 类型：magic bytes 白名单，禁止 SVG/HTML；响应 `nosniff`、`inline`。
- 大小：用户资产 2 MiB；工作区图片 5 MiB；上传/响应都检查。
- 隐私：签名 URL 加 `Referrer-Policy: no-referrer`；短 TTL；不记录 token 到日志。
- 外部 URL：A 阶段继续禁止；B 阶段才做代理和 SSRF 防护。

## 6. 数据模型与迁移

- `agent_runtime` 库：新增 `user_assets` 表（Alembic）。
- `hub_server` 库：`resumes` 增加 `photo_asset_id`（Alembic，nullable）。
- 无数据回填：旧简历照片为空，行为不变。

## 7. 测试

**后端（pytest）**

- 签名：正确/篡改/过期/错误用户/错误 workspace/错误 asset → 通过或拒绝。
- 路径：绝对路径、`..`、符号链接越界、目录、非图片、超大文件 → 拒绝。
- 类型：png/jpeg/webp/gif 通过；SVG、HTML、文本、扩展名伪造 → 拒绝。
- 上传：2 MiB 限制、magic bytes、用户隔离、数量/总字节配额。
- 删除：只能删自己的资产；删除后签名读取 404；不级联改简历。
- 简历：`photo_asset_id` 保存/读取/清空；空字符串清空；asset 归属校验；
  `save_resume`（含 checkpoint 恢复）不会清空已有照片。
- 读取：无需 Bearer；`Content-Type`、`nosniff`、`inline` 正确。

**前端**

- `extractImageRefs` / `rewriteRefs` 的纯函数测试（Node `node --test`，新增 npm test 脚本）。
- `findSavedResume(events)` 纯函数：从事件流里取最新 `save_resume` 的 `meta.data.id`。
- sanitize：外部 URL、`data:`、`javascript:`、`onerror`、`<style>`、表单仍被移除；
  受控 `<img>` 保留并带安全属性。
- 构建：`npm run build`。

**端到端**

- 开启工作区工具，让 agent 用 Pillow 生成 PNG，回复 `workspace:/...`，聊天正确显示。
- 打开已保存简历 → 上传照片 → 立即显示；清空/替换 → 预览更新。
- 新草稿上传照片 → 让 agent 保存简历 → 事件里拿到 id 后自动写入 → 刷新页面仍显示；
  新草稿开始后 pending 照片清空。
- 删除工作区/图片后，旧消息降级为 alt 文本。

## 8. 部署与配置

- 新增环境变量：
  - `AGENT_ASSET_SIGNING_KEY`（可选；空则从 `JWT_SECRET` 派生）
  - `AGENT_ASSET_URL_TTL`（默认 600）
  - `AGENT_IMAGE_MAX_BYTES`（默认 5 MiB）
  - `AGENT_ASSET_MAX_COUNT`（默认 50）、`AGENT_ASSET_MAX_BYTES`（默认 50 MiB）
- 部署顺序：先迁移两个库 → 部署 agent-runtime / hub-server → 部署 gateway（`Referrer-Policy`）→ 重建 sandbox（Pillow）。
- 网关：`/api/assets` 默认走 agent-runtime，无需新增规则；`/api/resume/*` 已在 agent-runtime。
- 回滚：前端可通过移除 `img` 放行恢复旧行为；后端签名接口保留不影响旧流程。

## 9. 风险与后续

- 签名 URL 泄露：TTL 短、范围窄、`Referrer-Policy`；如需更强，可加一次性 token。
- 图片解压炸弹/超大尺寸：A 阶段只限字节数；后续用 Pillow 校验尺寸像素并限制。
- EXIF/GPS：后续在上传时用 Pillow 重编码清理。
- SVG：A 阶段禁止；后续单独做消毒或隔离渲染。
- B 阶段：外部图片代理（SSRF 防护、域名白名单、缓存）。
- C 阶段：结构化简历 + 模板；届时再决定旧 Markdown 简历的迁移/只读方案。

## 10. 分期

| 阶段 | 内容 | 依赖 |
|---|---|---|
| A（本设计） | 受控图片资产、聊天工作区图片、简历照片、sandbox Pillow | — |
| B | 外部图片服务端代理（SSRF/域名/缓存） | A 的签名读取可复用 |
| C | 结构化简历 JSON + 内置模板 | A 的资产 id |
