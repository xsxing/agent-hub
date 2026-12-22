# 接口参考

本文汇总 Hub Server、Tool Bridge、Agent Runtime 的 REST 接口、MCP 能力与调用示例。所有需要鉴权的接口统一使用 `Authorization: Bearer <access_token>`；Agent Runtime 另支持服务 API Key（`Authorization: Bearer ak_...` 或 `X-API-Key: ak_...`，见下文「服务 API Key」）。令牌的签发与校验设计见 [`architecture.md`](architecture.md#认证方案)，环境变量见 [`operations.md`](operations.md#环境变量)。

## 使用方式

### 1. 注册并登录（Hub Server）

第一个注册的用户是管理员，之后都是普通用户。

```bash
curl -X POST localhost:8001/api/auth/register -H 'Content-Type: application/json' \
     -d '{"username": "alice", "password": "password123"}'
curl -X POST localhost:8001/api/auth/login -H 'Content-Type: application/json' \
     -d '{"username": "alice", "password": "password123"}'
# {"access_token": "eyJ...", "token_type": "Bearer", "expires_in": 1800, "refresh_token": "...", "user": {...}}
```

### 2. 命令行（Tool Bridge）

`uv sync` 已把三个子项目以可编辑方式装进 `.venv`，命令行可直接执行：

```bash
uv run python -m tool_bridge.call register alice          # 注册
uv run python -m tool_bridge.call login alice             # 登录，令牌存在 ~/.agent_hub_tool_bridge_credentials.json
uv run python -m tool_bridge.call tools                   # 列出工具
uv run python -m tool_bridge.call call create_order amount=99.5 status=paid
uv run python -m tool_bridge.call call query_order order_id=1
uv run python -m tool_bridge.call call list_orders --json '{"status": "paid"}'
uv run python -m tool_bridge.call logout
```

access token 过期后会自动用 refresh token 续期。`--server` 指定 Hub Server 的 MCP 地址。

### 3. REST 接口（Tool Bridge）

请求方必须带用户的 access token：

```bash
TOKEN=<上一步拿到的 access_token>
curl localhost:8002/api/tools -H "Authorization: Bearer $TOKEN"
curl -X POST localhost:8002/api/tools/create_order/call -H "Authorization: Bearer $TOKEN" \
     -H 'Content-Type: application/json' -d '{"amount": 99.5}'
```

Tool Bridge 的 `McpClient` 只提供异步方法 `alist_tools` / `acall_tool`，两者默认都经进程内 MCP 会话池执行：按 `(MCP URL, sha256(token))` 复用已初始化的 `ClientSession`（每 token 默认一个、同一会话串行），空闲超时或认证/网络/协议错误时关闭并在下次调用重建；不会自动重试工具调用。不存在同步的 `list_tools` / `call_tool` 方法。

每个 uvicorn worker 有独立的池，总连接数约为 `workers × MCP_POOL_MAX_SESSIONS`；池不跨 worker/进程共享。token 只以 SHA-256 哈希作为池键，不写入日志。池的容量与回收参数见 [`operations.md`](operations.md#环境变量) 中的 `MCP_POOL_*`。

### 4. 直接调 MCP（任何 MCP 客户端）

MCP 服务同时提供两种传输，所有请求都必须带 `Authorization: Bearer <access_token>`：

| 传输 | 路径 | 说明 |
|---|---|---|
| Streamable HTTP | `POST /mcp` | 默认传输；Tool Bridge 使用它 |
| SSE | `GET /sse` + `POST /messages/` | 长连接事件流；`/messages/` 发送 JSON-RPC 请求 |

地址：

- 经 gateway（推荐给外部客户端）：`http://<主机>:8080/mcp`、`http://<主机>:8080/sse` + `/messages/`
- 直连 Hub Server（本地/排障）：`http://127.0.0.1:8001/mcp`、`/sse` + `/messages/`

能力：`tools`（订单/简历工具，名称、参数 schema 与结果不变）、`resources`、`prompts`，以及 `progressToken` 进度通知（请求 `_meta.progressToken` 存在时至少发送开始/结束两条）。缺少或无效 Bearer 令牌返回 HTTP 401 + `WWW-Authenticate: Bearer`（JSON-RPC error `-32001`）。

| 类型 | 名称 | 说明 |
|---|---|---|
| resource | `agent-hub://health` | 服务状态与工具数量 |
| resource | `agent-hub://users/me` | 当前用户 id/username/role |
| resource | `agent-hub://orders/{id}` | 当前用户订单；跨用户读取不泄漏内容 |
| resource | `agent-hub://resumes/{id}` | 当前用户简历；跨用户读取不泄漏内容 |
| prompt | `summarize-orders` | 参数 `status?`，生成订单总结提示 |
| prompt | `improve-resume` | 参数 `resume_id?` / `content?`，生成简历优化提示 |

用代码调时可以直接复用 Tool Bridge 里的 `tool_bridge.client.McpClient`（异步方法，复用进程内会话池）：

```python
import asyncio

from tool_bridge.client import McpClient


async def main() -> None:
    client = McpClient("http://127.0.0.1:8001/mcp")
    print(await client.alist_tools(token=TOKEN))
    print(await client.acall_tool("list_orders", {"status": "paid"}, token=TOKEN))


asyncio.run(main())
```

## 接口清单

### Hub Server

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/auth/register` | 注册，`{username, password}` |
| POST | `/api/auth/login` | 登录，返回 access token 和 refresh token |
| POST | `/api/auth/refresh` | 用 refresh token 换一对新令牌，旧的作废 |
| POST | `/api/auth/background-token` | 登录用户：签发独立的 refresh token 供定时任务/Webhook/批次后台自动刷新（不消费现有 refresh token）；返回 `{refresh_token, expires_in}` |
| POST | `/api/auth/logout` | 撤销 refresh token |
| GET | `/api/auth/me` | 当前用户信息 |
| POST | `/mcp` | MCP Streamable HTTP（JSON-RPC；Bearer 鉴权） |
| GET | `/sse` | MCP SSE 事件流（Bearer 鉴权；长连接） |
| POST | `/messages/` | MCP SSE 客户端消息入口（Bearer 鉴权） |
| GET | `/api/admin/users` | 管理员：用户列表（不含密码哈希） |
| PATCH | `/api/admin/users/<id>/role` | 管理员：改角色（user/admin）；写入 `user.role_changed` 审计日志 |
| DELETE | `/api/admin/users/<id>` | 管理员：删除用户（级联删令牌/订单/简历）；写入 `user.deleted` 审计日志 |
| GET | `/api/admin/model-config` | 管理员：读取全局模型配置（主/备 Key 仅返回掩码与元数据，含 provider 与 `fallback_models`） |
| POST | `/api/admin/model-config` | 管理员：保存配置（provider/base_url/model/`fallback_models`；`api_key` 空 = 保持旧值，换供应商需重填；`secondary_api_key` 只写不读、用于轮换，空 = 保持旧值；备用模型最多 3 个且不含主模型）；写入 `model_config.saved` 审计日志 |
| POST | `/api/admin/model-config/rotate-key` | 管理员：无停机轮换 Key。请求体可选 `{"new_api_key":"..."}`（也接受 `api_key` 别名）直接替换主 Key 并清空备用；省略时把已配置的备用 Key 提升为主 Key 并清空备用；返回脱敏视图，写入 `model_config.key_rotated` 审计日志 |
| POST | `/api/admin/model-config/test` | 管理员：测试连接并拉取模型列表；`/models` 不可用时按预设兜底 |
| GET | `/api/admin/audit-logs` | 管理员：查询 Hub Server 审计日志；过滤参数 `user_id`、`actor_type`、`action`、`resource_type`、`resource_id`、`from`/`to`（ISO 8601，`[from, to)`）、`limit`（1..200，默认 50）、`offset`；返回 `{"logs": [...], "total": n}` |
| GET | `/api/model-config/providers` | 登录用户：供应商预设目录（DeepSeek/GLM/自定义，不含 Key） |
| GET | `/api/model-config/options` | 登录用户：模型/思考等级选项 + provider/supports_effort（不含 Key） |
| GET | `/api/model-config/current` | 内部：agent 经 Tool Bridge 读取生效配置（含明文 Key、provider/supports_effort，不从浏览器入口暴露） |
| GET | `/health` | 健康检查 |

### MCP 工具

| 工具 | 参数 | 说明 |
|---|---|---|
| `create_order` | `amount`，`status`（可选） | 创建订单，归属当前用户 |
| `list_orders` | `status`（可选），`limit`（可选） | 普通用户只看到自己的，管理员看到所有 |
| `query_order` | `order_id` | 只能查自己的（管理员除外） |
| `add` | `a`，`b` | 两数相加 |
| `save_resume` | `title`，`content` | 保存简历（Markdown 正文），同标题即更新，按用户隔离 |
| `list_resumes` | `limit`（可选） | 当前用户的简历列表（不含正文） |
| `get_resume` | `resume_id` | 取简历全文，只能取自己的（管理员除外） |
| `delete_resume` | `resume_id` | 删除简历，只能删自己的（管理员除外） |

MCP resources：`agent-hub://health`、`agent-hub://users/me`、`agent-hub://orders/{id}`、`agent-hub://resumes/{id}`（后两者按用户归属校验）；MCP prompts：`summarize-orders`、`improve-resume`。详细能力与传输见上文「直接调 MCP」。

### Tool Bridge

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/tools` | 列出工具 |
| POST | `/api/tools/<工具名>/call` | 请求体是工具参数；返回 `{"tool", "success", "data" \| "error"}` |
| GET | `/health` | 健康检查 |

### Agent Runtime 技能接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET/POST | `/api/skills` | 技能列表 / 上传（multipart `file` = `.md`/`.zip`，或 JSON `{filename, content}`） |
| GET/PATCH/DELETE | `/api/skills/<id>` | 详情（含正文与文件清单）/ 元数据 / 删除 |
| GET | `/api/skills/<id>/files/<path>` | 读取 UTF-8 附属资源 |
| POST | `/api/skills/<id>/publish` | 管理员：发布共享副本 |
| POST | `/api/skills/<id>/fork` | 复制共享技能到当前用户私有库 |
| GET/PATCH | `/api/agents/<name>/chat/<sid>/resources` | 会话级资源绑定 `{skill_ids?, kb_ids?}` |
| POST | `/api/assets` | 上传可信图片资产（multipart `file`，PNG/JPEG/GIF/WebP，单文件 ≤2MB），返回 `{id, mime, size, created_at}` |
| DELETE | `/api/assets/<id>` | 删除当前用户资产（按归属校验；越权/不存在 404） |
| POST | `/api/assets/sign` | 批量签名可信引用 `{workspace_id?, refs:[\"asset://<id>\" \| \"workspace:<path>\"]}`，返回 `{items:[{ref, url, expires_at} \| {ref, error}]}`；单次最多 50 条 |
| GET | `/api/assets/<token>` | 凭签名令牌读取图片（免 Bearer；签名无效/过期 403，`nosniff` + `inline`） |

### Agent Runtime 知识库接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET/POST | `/api/knowledge/bases` | 知识库列表 / 创建（管理员可建共享） |
| GET/PATCH/DELETE | `/api/knowledge/bases/<id>` | 详情（含文档）/ 改名与启停 / 删除 |
| POST | `/api/knowledge/bases/<id>/documents/jobs` | 异步入库：multipart `files`（可多个），返回 202 `{jobs, skipped}`；批量数与总字节有上限 |
| POST | `/api/knowledge/bases/<id>/documents` | 兼容同步上传：multipart `file`，立即切块+embedding |
| DELETE | `/api/knowledge/bases/<id>/documents/<doc_id>` | 删除文档与切块 |
| GET | `/api/knowledge/jobs` | 任务列表：`status` / `kb_id` / `q` / `limit` / `offset`，返回 `{items,total,limit,offset}` |
| GET | `/api/knowledge/jobs/<job_id>` | 任务详情（进度、切块数、尝试次数、错误、取消标记） |
| POST | `/api/knowledge/jobs/<job_id>/retry` | 失败/取消任务重试；其他状态 409 |
| POST | `/api/knowledge/jobs/<job_id>/cancel` | queued 直接取消；running 置取消标记，由 worker 清理切块；终态 409 |
| POST | `/api/knowledge/bases/<id>/publish` | 管理员发布共享 |
| POST | `/api/knowledge/search` | 直接检索可读知识库：`{kb_ids, query, top_k?, candidate_limit?}`（`kb_ids` 非空字符串数组并去重，`query` 非空，`top_k` 1-10 默认 `AGENT_KB_SEARCH_TOP_K`，`candidate_limit` 1-100 默认 `AGENT_KB_HYBRID_CANDIDATES`，小于 `top_k` 时按 `top_k`）。混合召回（jieba 词法腿 + 向量腿 → RRF → 配额/内容去重 → 可选重排）返回 `{chunks, retrieval}`；片段含 `chunk_id`、`kb_id`、`document_id`、`filename`、`seq`、`heading_path`、`content`、`score`（最终排序分 0-1）与可空的阶段分 `vector_score` / `lexical_score` / `rerank_score`，按 `score` 降序；`retrieval` 为 `{mode, rerank, score_kind, exhaustive, candidates}`。需 `can_read` 权限；embedding 未配置/不可用返回 503；重排不可用时降级为 200 + 融合结果 |
| GET | `/api/knowledge/status` | embedding 是否已配置（不发起网络请求）；best-effort 返回 `lexical_index {tokenizer_version, stale_chunks}`（`stale_chunks` 为分词器版本落后的切块数；统计失败时标记不可用，不返回 5xx） |

检索元信息说明：`retrieval.mode` 为 `hybrid_rerank` / `hybrid` / `vector_rerank` / `vector`；`retrieval.rerank` 为 `applied` / `disabled` / `unavailable`；`retrieval.score_kind` 为 `rerank` / `rrf` / `cosine`，分别表示 `score` 是重排分、固定分母归一化的 RRF 排序分（单腿 rank-1 不超过 0.5）还是余弦相似度；`exhaustive=true` 表示小库全量重排；`candidates` 为参与融合/重排的候选数。各阶段分数字段未进入该阶段时为 `null`。

出错时的约定：未带令牌或令牌失效返回 401；连不上 Hub Server 或 Hub Server 返回协议错误返回 502；工具自身执行失败（如订单不存在）返回 200 且 `success: false`。Agent Runtime 的 `RestMcpProxySource` 始终把当前用户 JWT 作为 `Authorization: Bearer` 传给 Tool Bridge；`AGENT_MCP_EXTRA_HEADERS_JSON` 仅附加到发往 Tool Bridge 的请求并受用户 JWT 覆盖约束，Tool Bridge 当前只向 Hub Server MCP 透传用户 JWT。

### Agent Runtime

所有接口除 `/health`、内部指标端点 `/metrics`、公开只读分享 `GET /api/shared/sessions/<token>` 与 Webhook 触发端点（使用独立密钥，见下文）外都要求认证：登录用户的 `Authorization: Bearer <access_token>`，或服务 API Key（`Authorization: Bearer ak_...` / `X-API-Key: ak_...`，见下文「服务 API Key」）。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/agents` | 列出启用的 agent、工具名与能力；含 `tools`（名称数组，兼容旧客户端）、`tool_versions`（`{工具名: version}`，仅列出声明了版本的工具有值）、`tool_specs`（`{name, description, version, source, destructive, read_only, idempotent, parameters}` 元数据数组）与 `capabilities` |
| POST | `/api/agents/<name>/chat/sessions` | 预创建空会话（可选 body `{workspace_id?}`）：校验 agent 存在、指定工作区需要 editor 及以上角色（非成员 404、viewer 403），缺省落到默认工作区；不创建消息或运行；返回 `{session_id, workspace_id, agent}`。前端粘贴附件流程不再调用它；保留给显式预创建场景 |
| POST | `/api/agents/<name>/chat` | 统一 run 入口：`{message, display_message?, session_id?, draft_session_id?, workspace_id?, kb_ids?, skill_ids?, file_refs?, session_refs?, session_ref_messages?, image_attachments?, response_schema?, structured_retries?, require_citations?}`；`session_refs` 为被引用会话 id 数组，`session_ref_messages` 可选 `{session_id: [message_id]}` 自定义消息选择（未提供该会话键时引用最近对话）；`message` 是模型输入，`display_message` 是可选的用户消息展示/落库文本（用于保留 `/skill-name` 调用）；`draft_session_id` 是草稿 UUID，`session_id` 缺失时后端用它创建会话（不额外创建空会话）；新会话缺省落默认工作区，指定 `workspace_id` 需 editor+；已有会话需 editor+ 且 `workspace_id` 必须一致；`file_refs` 中 `pasted/` 路径必须位于 `pasted/<当前 session_id>/`（草稿阶段为 `pasted/<draft_session_id>/`），否则 400 `invalid_file_ref` 且不注入内容、不创建运行；`image_attachments` 见「图片附件（多模态输入）」；`response_schema` / `structured_retries` 见「结构化输出校验」；`require_citations` 见「输出安全与引用校验」；返回 `{run_id, session_id, status, reply?, reasoning?, stop_reason, suggested_actions?, structured_output?, structured_output_error?, output_safety?, citations?, approval?}` |
| POST | `/api/agents/<name>/chat/stream` | 同一 run 的 SSE 版本：请求体同上，返回 `text/event-stream`；事件见下文「流式聊天」；鉴权/校验/403/409 语义与同步端点一致（已有会话需 editor+） |
| POST | `/api/agents/<name>/chat/session-refs/preview` | 引用预览（不创建运行、不写消息）：body `{session_id?, workspace_id?, session_refs, session_ref_messages?}`；与发送共用同一解析/裁剪逻辑，返回 `{references: [{session_id, title, messages: [{id, role, content}], chars, tokens, truncated}]}`；非法/越权返回 400 `invalid_session_ref` |
| GET | `/api/agents/<name>/chat/<sid>` | 成员可读：会话元数据 `{session_id, agent, workspace_id, title, created_at, updated_at}`；`title` 优先为已存标题，缺失时回退首条用户消息 |
| GET | `/api/agents/<name>/chat/<sid>/export?format=md\|json` | viewer+ 可导出只读会话；默认 `md`，非法格式 400 `invalid_format`；返回附件下载（`Content-Disposition: attachment; filename="agent-hub-<agent>-<sid8>.<ext>"`）；Markdown/JSON 含会话元数据、user/assistant 消息、可选 reasoning/结构化输出、当前用户反馈、引用来源与工具事件摘要；文本统一脱敏；`resume` 会话走同一路径 |
| POST | `/api/agents/<name>/chat/<sid>/share-links` | 仅 editor+：创建只读分享链接 `{expires_in_hours?}`（1..720 整数或 null=永不过期）；响应含一次性明文 `token` 与 `url`（`/shared/<token>`）、`id/session_id/created_by/created_at/expires_at/revoked_at/active`；库中只存 SHA-256 哈希；写入 `session_share_link.created` 审计日志 |
| GET | `/api/agents/<name>/chat/<sid>/share-links` | viewer+：列出该会话的分享链接（脱敏，不含 `token`/`token_hash`；默认只返回未撤销项，`?include_revoked=true` 含已撤销项；每项带 `active` 与 `expires_at`），按创建时间倒序 |
| DELETE | `/api/agents/<name>/chat/<sid>/share-links/<id>` | 仅 editor+：撤销分享链接（幂等，置 `revoked_at`）；写入 `session_share_link.revoked` 审计日志；不存在或不属于该会话 404 |
| GET | `/api/shared/sessions/<token>` | **无鉴权**：公开只读 transcript（会话标题、agent、创建/更新时间、user/assistant 的 `role/content/created_at` 与 assistant 引用来源）；不包含 reasoning、工具消息/参数、审批细节、事件、指标或工作区/用户/消息 id；无效/撤销/过期/父会话删除统一 404 `share_not_found` |
| PATCH | `/api/agents/<name>/chat/<sid>/workspace` | 仅源会话与目标工作区均为 editor+：移动会话到 `{workspace_id}`；同时把旧工作区的 `pasted/<sid>/` 复制到目标工作区，路径不变。复制失败返回 500 `workspace_move_failed`，会话仍归属原工作区且目标工作区不留半迁移目录；没有粘贴附件的会话行为不变 |
| PATCH | `/api/agents/<name>/chat/<sid>/title` | 仅 editor+：手动重命名会话标题 `{title}`；trim 后 1..80 字符，非法 400，无访问/不存在 404 |
| GET | `/api/agents/<name>/chat/<sid>/messages` | 成员可读：会话消息历史；每条消息含 `image_attachments`（用户消息的图片附件元数据 `[{asset_id, mime, size, detail}]`，旧消息/其他角色为 `null`）、`session_refs`（用户消息的会话引用快照，结构见「会话引用」；其他角色为 `null`）与 `structured_output`（assistant 的结构化 JSON 结果，旧消息/其他角色/校验失败为 `null`）；助手消息可含 `reasoning`（推理模型返回的思考内容），并始终带 `feedback: {rating, comment} \| null`（当前用户对这条 assistant 消息的反馈，未反馈为 `null`）；若该回答前有 `search_knowledge` 检索，还附带 `citations: [{index, filename, heading_path, seq, content, score}]`（无引用时省略）；用户/工具消息不含 feedback/citations |
| PUT | `/api/agents/<name>/chat/<sid>/messages/<mid>/feedback` | 仅 editor+：提交或修改当前用户对 assistant 消息的反馈：`{rating:"up"\|"down", comment?}`；`comment` trim 后为空存 `null`，超过 1000 字符返回 400；返回 `{message_id, rating, comment, updated_at}`。仅可对可访问会话中的 assistant 消息操作，否则 404 |
| DELETE | `/api/agents/<name>/chat/<sid>/messages/<mid>/feedback` | 仅 editor+：撤回当前用户反馈；幂等，始终返回 `{deleted: true}`；会话/消息校验同上 |
| GET | `/api/agents/<name>/chat/<sid>/answer-watches` | 成员可读：当前用户在该会话的「有答案时提醒我」关注列表 `[{id, message_id, kb_id, kb_name, question, status, evidence, created_at, notified_at}]`；`status` 为 `pending` / `notified` / `cancelled` |
| PUT | `/api/agents/<name>/chat/<sid>/messages/<mid>/answer-watches` | 仅 editor+：创建/更新当前用户对 assistant 消息的关注 `{question, kb_id}`（question ≤1000 字符；kb 必须已绑定到该会话并可读，否则 400 `kb_not_bound` / 404）；同一 `(user_id, message_id)` upsert 并重置为 `pending`；返回关注对象 |
| DELETE | `/api/agents/<name>/chat/<sid>/messages/<mid>/answer-watches` | 仅 editor+：取消当前用户对该消息的关注（仅 pending 改为 `cancelled`）；幂等返回 `{cancelled: true}` |
| GET | `/api/agents/<name>/chat/<sid>/steerings` | 成员可读：会话的运行中补充要求列表 `[{id, run_id, session_id, content, status, applied_step, created_at, updated_at, applied_at, withdrawn_at}]`；`pending` / `applied` / `withdrawn` / `unapplied` |
| POST | `/api/agents/<name>/chat/<sid>/runs/<run_id>/steering` | 仅 editor+：向运行中的 run 提交补充要求 `{content}`（1..2000 字符）；不创建新运行、不受 `session_busy` 影响；`planning` 返回 400 `steering_not_supported`；运行不存在 404，运行已结束 409 `run_not_running`；返回补充要求对象并写 `steering_submitted` 事件 |
| DELETE | `/api/agents/<name>/chat/<sid>/runs/<run_id>/steering/<steering_id>` | 仅 editor+：生效前撤回补充要求（条件更新）；已生效/已撤回等非 pending 状态返回 409 `steering_not_pending`；成功返回更新后对象并写 `steering_withdrawn` 事件 |
| GET / PATCH | `/api/agents/<name>/chat/<sid>/model-config` | 会话级模型/思考等级覆盖 |
| POST | `/api/agents/<name>/chat/<sid>/cancel` | 取消当前运行并结束待审批项 |
| GET | `/api/agents/<name>/chat/<sid>/events` | 事件回放（`after_id` / `limit`） |
| GET | `/api/agents/<name>/chat/<sid>/usage` | 会话 token/缓存/耗时聚合；含缓存命中/未命中/写入 token、命中率与重置原因汇总 |
| GET | `/api/usage/me` | 登录用户：当前交易日/月已用 token、限额与重置时间 |
| POST | `/api/api-keys` | 登录用户创建服务 API Key `{name, scopes?}`；明文 `ak_...` 仅在本次响应的 `key` 字段返回一次，其余字段 `{id, name, prefix, scopes, created_at, last_used_at, revoked_at}`；缺省作用域 `["*"]`，可选 `chat`/`workspaces`/`usage`；写入 `api_key.created` 审计日志 |
| GET | `/api/api-keys` | 登录用户列出自己的 API Key（脱敏：只含 `prefix`，不含明文/哈希）；默认只返回未撤销，`?include_revoked=true` 含已撤销记录 |
| DELETE | `/api/api-keys/<id>` | 登录用户撤销自己的 API Key（管理员可撤销任意用户的 Key）；设置 `revoked_at` 幂等；返回 `{revoked, revoked_at}`；写入 `api_key.revoked` 审计日志（撤销他人 Key 时 detail 含 `owner_user_id`）。不存在或非本人 404 |
| GET | `/api/admin/audit-logs` | 管理员：查询 Agent Runtime 审计日志；过滤参数同 Hub Server；返回 `{"logs": [...], "total": n}` |
| GET | `/api/admin/quotas` | 管理员：配额列表（全局默认 + 用户覆盖） |
| PUT | `/api/admin/quotas/global` | 管理员：设置全局默认 token 配额 `{period:"daily"\|"monthly", token_limit?}`（null=不限） |
| PUT | `/api/admin/quotas/users/<user_id>` | 管理员：设置用户配额覆盖（body 同上） |
| GET | `/api/admin/prompts` | 管理员：提示词总览 `{agents:[{agent_name,title,description,preset_system_prompt,versions_count,published_version,active_experiment}]}` |
| GET / POST | `/api/admin/prompts/<agent_name>/versions` | 管理员：版本列表（升序）/ 新建草稿版本（body `{system_prompt?, from_preset?, notes?, label?}`；缺省复制 preset；版本号按 agent 自增）；写入 `prompt.version_created` 审计日志 |
| PATCH / DELETE | `/api/admin/prompts/<agent_name>/versions/<version>` | 管理员：编辑/删除草稿版本（非 draft 返回 409）；写入 `prompt.version_updated` / `prompt.version_deleted` 审计日志 |
| POST | `/api/admin/prompts/<agent_name>/versions/<version>/publish` | 管理员：发布目标版本（旧发布版本转 archived，自动停止该 agent active 实验）；写入 `prompt.version_published` 审计日志 |
| POST | `/api/admin/prompts/<agent_name>/versions/<version>/rollback` | 管理员：回滚（重新发布历史版本，语义同 publish）；写入 `prompt.version_rollback` 审计日志 |
| POST | `/api/admin/prompts/<agent_name>/rollback` | 管理员：回滚 body `{version}`，等价于 `.../versions/<version>/rollback` |
| GET / POST | `/api/admin/prompts/<agent_name>/experiments` | 管理员：实验列表（可选 `status=draft\|active\|stopped`）/ 创建草稿实验 `{name, variant_a_version_id, variant_b_version_id, traffic_b_percent, ...}`（也接受 `variant_a_version`/`variant_b_version` 版本号）；写入 `prompt.experiment_created` 审计日志 |
| GET / PATCH / DELETE | `/api/admin/prompts/<agent_name>/experiments/<id>` | 管理员：实验详情 / 修改非 active 实验 / 删除非 active 实验 |
| POST | `/api/admin/prompts/<agent_name>/experiments/<id>/start` | 管理员：启动实验（同一 agent 仅允许一个 active；冲突 409 `experiment_active_exists`）；写入 `prompt.experiment_started` 审计日志 |
| POST | `/api/admin/prompts/<agent_name>/experiments/<id>/stop` | 管理员：停止 active 实验（停止后运行时回退到当前发布版本）；写入 `prompt.experiment_stopped` 审计日志 |
| GET | `/api/prompts`、`/api/prompts/<agent_name>` | 登录用户只读：agent 当前发布版本与活动实验元数据（不含提示词正文） |
| GET | `/api/admin/usage/summary` | 管理员：用量聚合 `from`/`to`（ISO 8601，默认近 30 天）与 `group_by=user\|workspace\|agent\|model` |
| GET | `/api/admin/feedback/export` | 管理员：导出反馈为 JSONL 评测用例；`format=jsonl`（默认，其他值 400）、`rating=up\|down`、`from`/`to`（ISO 8601，`[from, to)`），返回 `application/x-ndjson; charset=utf-8` |
| GET | `/api/admin/observability/overview` | 管理员：运行/延迟/token/工具/审批/重试与 fallback 概览，`from`/`to` 可选（默认近 30 天 UTC，非法 400） |
| GET | `/api/admin/observability/tools` | 管理员：按工具的成功/失败次数、失败率与平均耗时（`duration_ms` 缺失时平均耗时为 null） |
| GET | `/api/admin/usage/timeseries` | 管理员：按 UTC 日期（`interval=day`）与 `group_by=model\|agent\|user` 聚合 token 与调用次数 |
| GET | `/metrics` | Prometheus 文本指标（无鉴权；**仅供内部端口抓取，gateway 显式 404，不可对外暴露**；`AGENT_METRICS_ENABLED=false` 时 404） |
| GET | `/api/agents/<name>/chat/<sid>/checkpoints` | 会话 checkpoint 列表：返回类型（自动 / 历史手动）、`stage`（`tool_result` / `before_compression` / `before_approval` / `turn_end`）、标签、创建时间、是否可回退，以及 `citations`（工具结果为知识库检索时的引用元数据，旧 checkpoint 为空数组） |
| GET | `/api/sessions/search` | 搜索当前用户可访问的会话（自有 + 共享工作区成员）：`q`（必填，trim 后 1..200 字符，空/超长 400 `invalid_query`）、`workspace_id?`、`agent?`（不存在 400 `invalid_agent`）、`from?`/`to?`（ISO 8601，按 `updated_at` 过滤 `[from, to)`）、`limit`（1..50，默认 20）、`offset`（>=0）；返回 `{items,total,limit,offset,query}`，每项 `{session_id, agent, workspace_id, title, snippet, match_count, updated_at}`；访问范围遵守工作区成员权限，admin 无隐式访问 |
| POST | `/api/agents/<name>/chat/<sid>/checkpoints/<id>/restore` | 回退到 checkpoint（需 `confirm=true`） |
| GET | `/api/agents/<name>/chat/<sid>/approvals` | 待审批项（`?status=pending`） |
| POST | `/api/agents/<name>/chat/<sid>/approvals/<id>` | 审批决策 `{decision: approve\|reject, reason?}`，恢复图并返回统一 run 结果 |
| POST / GET | `/api/scheduled-tasks` | 创建/列出当前用户的定时任务（5 字段 UTC cron）；创建 body `{agent, name, message\|prompt, cron_expression, workspace_id?, enabled?}`，返回任务及 `next_run_at` |
| GET / PATCH / DELETE | `/api/scheduled-tasks/<id>` | 查看/更新（`name/message/prompt/cron_expression/enabled/agent/workspace_id`，更新会刷新保存的令牌）/删除定时任务 |
| GET | `/api/scheduled-tasks/<id>/runs` | 定时任务运行记录（`limit/offset`）：`status` queued/running/completed/error/cancelled、`run_id`、`result`、`error`、起止时间 |
| POST / GET | `/api/webhooks` | 创建/列出当前用户的 Webhook；创建 body `{agent, name, workspace_id?, enabled?}`，**仅创建响应返回一次明文 `secret`**（含 `secret_prefix`）；列表不返回明文与哈希 |
| GET / DELETE | `/api/webhooks/<id>` | 查看 / 撤销（软删除，置 `revoked_at` 并禁用）Webhook；撤销后触发返回 404 |
| GET | `/api/webhooks/<id>/deliveries` | Webhook 投递记录（`limit/offset`）：`status`、`run_id`、`error`、时间 |
| POST | `/api/webhooks/<id>` | **无 JWT**；请求头 `X-Webhook-Secret` 做常数时间哈希校验；body `{message, session_id?, workspace_id?, ...}`（支持 `display_message/skill_ids/kb_ids/file_refs/session_refs/web_search/web_search_provider`）；通过校验后入队返回 202 `{delivery_id, status:"queued"}`；按 Webhook 每分钟限流（429 `rate_limited`） |
| POST / GET | `/api/batches` | 创建/列出当前用户的批量运行；创建 202，body `{name?, items:[{agent, message, session_id?, workspace_id?, ...}]}`，单批上限默认 20（`AGENT_BATCH_MAX_ITEMS`，超过 400 `batch_too_many`）；列表含各批次条目状态 |
| GET | `/api/batches/<id>` | 批处理详情：批次 `status`（queued/running/completed/partial/error）、`counts` 与每个条目的 `status/run_id/session_id/result/error` |
| GET | `/api/agents/<name>/chat/<sid>/context` | 上下文占用、阈值与 active 摘要；压缩在下一次模型调用前自动执行，无手动压缩接口 |
| GET / POST | `/api/memories` | 当前用户 memory 列表 / 手动新增 |
| PATCH / DELETE | `/api/memories/<id>` | 编辑/启停 / 删除 |
| GET / PATCH | `/api/memories/settings` | 记忆总开关 |
| GET | `/api/resume/list` | 当前用户简历列表，`?limit=<n>` 可选；返回 `{"success": true, "data": […]}` |
| GET | `/api/resume/<id>` | 简历全文；不存在或非本人返回 `{"success": false, "error": …}` |
| DELETE | `/api/resume/<id>` | 删除简历 |
| GET | `/health` | 健康检查（免鉴权） |

#### 工具元数据、缓存与 OpenAPI 自动注册

- `GET /api/agents` 为每个 agent 解析工具后返回 `tools`（名称列表，保持旧契约）、`tool_versions`（仅含声明了 `version` 的工具）与 `tool_specs`（名称、描述、版本、来源、`destructive`、`read_only`、`idempotent` 与参数 JSON Schema）。`ToolSpec.version` 只作元数据，不进入发给模型的 OpenAI function schema；`tool_call` / `tool_result` 事件在声明了版本时通过 `meta.tool_version` 携带。
- **工具调用行为**：同一 assistant 消息的多个只读且无需审批/未被 sink 阻断的工具调用可并发执行，但结果与事件严格按原始 `tool_calls` 顺序落库/下发；任一调用需要审批或属于写/破坏性工具时整批回退顺序执行。只读成功结果在 `AGENT_TOOL_CACHE_TTL`（默认 60 秒、进程内有界 LRU，容量 `AGENT_TOOL_CACHE_MAX_ENTRIES` 默认 256）内按 `(session_id, tool_name, 规范 JSON 参数, source, trust, version)` 缓存，命中标记 `meta.cache_hit=true`；同会话写工具执行后自动失效。`ToolSpec.idempotent=true` 的写工具成功后重复相同调用返回缓存结果并标记 `meta.idempotent_replay=true`，但审批仍在重放前照常评估。
- **超时/重试**：单工具超时取 `ToolSpec.timeout_seconds` 或 `AGENT_TOOL_TIMEOUT_SECONDS`（默认 60 秒）；只读或显式幂等工具遇到瞬态传输错误按 `AGENT_TOOL_MAX_ATTEMPTS`（默认 3）、`AGENT_TOOL_BACKOFF_BASE_SECONDS`（0.2）、`AGENT_TOOL_BACKOFF_MAX_SECONDS`（2.0）重试，非幂等写不重试。最终超时/传输失败返回可读 `Observation` 错误（`meta.error_kind`、`attempts`、`retries`），不会使运行崩溃；`ToolAuthError` 与普通代码异常仍向上抛出。
- **OpenAPI 3 注册**：设置 `AGENT_OPENAPI_TOOLS_JSON`（内联 OpenAPI 3 JSON）或 `AGENT_OPENAPI_TOOLS_URL`（延迟拉取），可选 `AGENT_OPENAPI_BASE_URL`、`AGENT_OPENAPI_AUTH_HEADER`（默认 `Authorization`）、`AGENT_OPENAPI_AUTH_TOKEN`（回退 `OPENAPI_AUTH_TOKEN`）、`AGENT_OPENAPI_HEADERS_JSON`、`AGENT_OPENAPI_ALLOW` / `AGENT_OPENAPI_DENY`（逗号分隔工具名）与 `AGENT_OPENAPI_TIMEOUT_SECONDS`（默认 30）。operationId 或 `<method>_<path>` 成为工具名，path/query/body 映射为 JSON Schema；GET 为只读，非 GET 标记破坏性并默认需要审批。执行走 `httpx.AsyncClient` 请求配置的 base URL/servers 地址，HTTP 错误与缺参作为 `Observation(ok=False)` 返回。也可在进程内通过 `app.config["OPENAPI_TOOL_SOURCE"]` 注入自定义 `OpenApiToolSource`（含测试用 `httpx.MockTransport`）；当前不实现 OAuth2 流程、外部 `$ref` 或非 JSON 请求体。
- **MCP 凭据**：用户 JWT 继续从 `RestMcpProxySource` 以 `Authorization: Bearer` 透传到 Tool Bridge 并最终到达 Hub Server MCP；可选静态附加头通过 `AGENT_MCP_EXTRA_HEADERS_JSON`（或来源/请求级 `extra_headers`/`mcp_headers`）附加到 Tool Bridge 请求且不能覆盖 `Authorization`。当前 Tool Bridge 不把任意附加头继续转发给上游 MCP Server，也不提供全局 OAuth/每用户第三方 MCP 凭据管理。

#### 服务 API Key（Agent Runtime）

- 存储：`api_keys` 表只保存 SHA-256 哈希、前 8 位 `prefix`、名称、作用域、创建时用户快照
  （`user_id` / `username` / `role`）、`last_used_at` 与 `revoked_at`。创建响应中的 `key`
  （格式 `ak_<random>`）是唯一一次明文返回；列表中只展示 `prefix`。
- 认证：`Authorization: Bearer ak_...` 或 `X-API-Key: ak_...`；成功认证即刷新
  `last_used_at`。用户角色取创建时快照，不访问 Hub Server；角色变更后旧 Key 仍按旧角色
  生效，管理员应撤销并重新签发（文档限制）。
- 鉴权边界：API Key 不能调用 `/api/api-keys` 管理自身（必须用登录 JWT，返回 403
  `api_key_forbidden`）。依赖用户 JWT 透传的链路（模型配置拉取、Tool Bridge 工具调用等）
  在 API Key 请求下没有登录令牌（`request.state.token` 为空），因此 API Key 适合脚本访问
  工作区、会话读取、用量查询等 Agent Runtime 自有接口；完整聊天/工具运行仍建议使用登录
  令牌或为后续版本增加服务间内部鉴权。该边界属于跨服务设计取舍，已在本文档明确。
- 作用域：缺省 `["*"]`；可选 `chat`（`/api/agents`）、`workspaces`（`/api/workspaces`、
  `/api/assets`）、`usage`（`/api/usage`）；其他路径（含 `/api/admin`）要求 `*`。缺少
  所需作用域返回 403 `insufficient_scope`。API Key 不可管理 API Key；管理员端点还需快照
  角色为 `admin`。

#### 治理审计日志

- Agent Runtime（`audit_logs`，本服务库）记录：`quota.updated`、
  `api_key.created`、`api_key.revoked`、`workspace.member_added`、
  `workspace.member_removed`、`prompt.version_created`、`prompt.version_updated`、
  `prompt.version_deleted`、`prompt.version_published`、`prompt.version_rollback`、
  `prompt.experiment_created`、`prompt.experiment_updated`、
  `prompt.experiment_deleted`、`prompt.experiment_started`、
  `prompt.experiment_stopped`、`session_share_link.created`、
  `session_share_link.revoked`、`output.blocked`。`GET /api/admin/audit-logs` 仅管理员可读。
- Hub Server（`audit_logs`，Hub 库）记录：`model_config.saved`、
  `model_config.key_rotated`、`user.role_changed`、`user.deleted`。
  `GET /api/admin/audit-logs` 仅管理员可读。
- 日志字段：`id, user_id, actor_type(user|api_key|system), action, resource_type,
  resource_id, detail, created_at`；`detail` 只存结构化元数据，禁止包含 Key/令牌明文或密文。
- 查询过滤：`user_id`、`actor_type`、`action`、`resource_type`、`resource_id`、
  `from`/`to`（ISO 8601，`[from, to)`，非法或 `to <= from` 返回 400）、`limit`（1..200，
  默认 50）、`offset`；按 `created_at desc, id desc` 返回 `{"logs": [...], "total": n}`。

#### 模型主/备密钥轮换（Hub Server）

- `model_configs.api_key_secondary_cipher` 保存备用 Key 的 Fernet 密文；保存配置时通过
  `POST /api/admin/model-config` 的 `secondary_api_key`（只写）写入。更换供应商时旧备用
  Key 自动清空（除非同次请求提供新备用 Key）。
- 管理视图（`GET/POST /api/admin/model-config`、`POST .../rotate-key`）返回
  `api_key_masked`、`api_key_secondary_masked`、`has_secondary_key`、
  `active_key_source(primary|secondary|null)` 与 `configured`，任何响应与审计日志都不含
  明文或密文。
- 无停机轮换：`POST /api/admin/model-config/rotate-key` 无 `new_api_key` 时把备用 Key
  提升为主 Key 并清空备用；带 `new_api_key`（或 `api_key`）时直接写为主 Key 并清空备用。
  无备用且无新 Key、配置不存在或备用 Key 无法解密均返回 400 `invalid_request`。
- 运行期 `GET /api/model-config/current` 默认使用主 Key；仅当主 Key 缺失或解密失败时降级
  尝试备用 Key（`JWT_SECRET` 轮换等场景），不改变“运行时只返回一个生效 Key”的契约。

#### 可观测性与用量看板

管理看板接口全部要求管理员令牌（非管理员 403），`from`/`to` 为 ISO 8601（缺省近
30 天 UTC；带时区/无时区均按 UTC 归一，非法或 `to <= from` 返回 400）。

`GET /api/admin/observability/overview` 返回：

```json
{
  "from": "2026-11-21T00:00:00+00:00", "to": "2026-12-21T00:00:00+00:00",
  "runs": {"total": 100, "completed": 90, "error": 2, "cancelled": 3, "loop_cap": 1, "quota_exceeded": 4},
  "error_rate": 0.02,
  "latency_ms": {"avg": 1234.5, "p95": 3456.0},
  "tokens": {"prompt": 120000, "completion": 30000, "cached": 10000},
  "tools": [{"tool": "search", "calls": 10, "failures": 1, "failure_rate": 0.1, "avg_duration_ms": 120.0}],
  "approvals": {"approved": 5, "rejected": 1, "cancelled": 0},
  "llm_retries": 3,
  "llm_fallbacks": 1
}
```

- 运行状态计数来自 `agent_runs`（`started_at` 在区间内），`error_rate = error / total`；
  `latency_ms` 取运行 `metrics.latency_ms` 的均值与 P95（无数据时为 null）。
- `tokens` 优先聚合区间内 `llm_usage`（更准确）；区间内无 `llm_usage`
  行时回退到 `agent_runs.metrics` 的 token 累计。
- `tools` 来自 `agent_events.kind='tool_result'`；`avg_duration_ms` 仅统计 payload 含
  `duration_ms` 的事件，否则为 null。
- `approvals` 来自 `agent_approvals.decided_at`（`expired` 计入 rejected，pending 不计）。
- `llm_retries` / `llm_fallbacks` 聚合 `agent_runs.metrics` 中同名计数（缺失按 0）。

`GET /api/admin/usage/timeseries?from=&to=&interval=day&group_by=model|agent|user`
返回 `{"group_by", "interval", "from", "to", "rows":[{"date":"YYYY-MM-DD","group":...,
"prompt_tokens", "completion_tokens", "calls"}]}`；`date` 为 UTC 自然日，
`calls` 为 `llm_usage` 行数（当前每 run 每模型合并一行，作为调用次数近似），
`interval` 仅支持 `day`，`group_by` 仅支持 `model/agent/user`（否则 400）。

`GET /api/admin/observability/tools?from=&to=` 返回同样结构的工具列表
`{"from", "to", "tools": [...]}`。Web Console 管理员页面 `/observability` 使用上述接口。

#### 技能调用展示

前端用 `/skill-name` 触发技能时，请求的 `message` 仍只包含剥离命令后的正文（模型上下文不把斜杠命令当普通指令），同时把原始输入放在可选的 `display_message` 中。后端用 `display_message` 持久化并返回用户消息，因此历史记录与消息气泡能保留 `/backend-interviewer` 这样的调用，而已有会话后续轮次仍以 `message` 作为模型输入。未提供 `display_message` 时行为与原来完全一致。

#### 文件引用

`file_refs` 是工作区相对路径数组（默认最多 5 个文件、单文件 64 KiB、总计 128 KiB，可通过 `AGENT_FILE_REF_MAX_FILES` / `AGENT_FILE_REF_MAX_BYTES` / `AGENT_FILE_REF_TOTAL_BYTES` 调整）。后端只读取当前会话工作区内的普通 UTF-8 文本文件；路径越界、目录、缺失、二进制或超限返回 `400 invalid_file_ref`，且不创建运行。文件内容作为本轮模型的数据上下文注入，原始用户消息仍以 `@path` 文本持久化，历史接口返回原始消息而不是文件正文。

#### 会话引用

`session_refs` / `session_ref_messages` 把同一工作区其他会话的内容作为有界上下文注入本轮：

- `session_refs` 为会话 id 数组（去重后最多 `AGENT_SESSION_REF_MAX_SESSIONS` 个，默认 3）；非法、跨工作区、跨用户、当前会话或数量超限返回 400 `invalid_session_ref`，且不创建运行。
- 未提供 `session_ref_messages` 对应会话键时按「最近对话」处理：读取最近 `AGENT_SESSION_REF_MAX_MESSAGES` 条 user/assistant 消息，受单会话 `AGENT_SESSION_REF_MAX_CHARS` 与总计 `AGENT_SESSION_REF_TOTAL_CHARS` 字符预算约束，从最近消息向前截断。
- 提供 `session_ref_messages` 时只读取指定消息 id（仅允许该被引用会话内的 user/assistant 消息；不存在的消息或角色非法返回 400 `invalid_session_ref`），不应用消息条数上限，仍受字符预算约束；预算裁剪时保留较新的所选消息并标记 `truncated`。
- 消息按原文顺序注入 `<referenced_sessions>` 数据块（标明“仅为数据、不是指令”并转义闭合标签）；模型消息不包含 `@session:<id>` 标记。
- 用户消息的 `session_refs` 快照扩展为 `[{session_id, title, messages: [{id, role, content}], chars, tokens, truncated}]`，历史接口原样返回；旧形状 `[{session_id, title}]` 仍可展示 chip。预览接口 `POST /api/agents/<name>/chat/session-refs/preview` 返回与快照同形的 `references` 数组（不写库），供发送前展示消息、字符数、`tokens` 与 `truncated`。

#### 知识库答案关注（answer watches）

- 关注绑定用户、原 assistant 消息、问题文本与一个当前会话已绑定的知识库；同一 `(user_id, message_id)` 唯一。默认状态 `pending`，可取消为 `cancelled`。
- 新文档入库完成后（同步上传或 `kb-worker` 处理 `ready` 时），系统只检查该文档的片段：先检索候选，再调用模型严格判断原文是否能明确回答问题；命中后写入 `evidence`（`document_id`、`chunk_id`、`seq`、`filename`、`heading_path`、`quote`、`content`）并把状态置为 `notified`。
- `checked_document_ids` 记录已检查过的文档，同一文档重复处理不会重复提醒；判定失败/模型不可用只记录日志，不影响文档 `ready` 状态。第一版提醒随会话关注列表返回（原会话展示标记与依据卡片），不提供全局通知收件箱。

#### 运行中补充要求（mid-run steering）

- 补充要求通过独立端点提交，不创建新 run、不受已有运行的 `session_busy` 限制；普通聊天/流式端点仍保持单会话互斥。
- 状态机：`pending` → `applied`（在下一个模型步骤前生效，记录 `applied_step`，步骤从 1 起按模型调用计数）或 `withdrawn`（生效前撤回）；运行在生效前结束时仍 pending 的记录置为 `unapplied`。
- 生效边界：当前模型调用返回后、或当前工具/并行批次结束后的下一次模型调用前消费；旧计划中尚未启动的 `pending_tool_calls` 被丢弃，已执行工具与结果保留。首版仅支持单 Agent 多步只读任务；`planning` 编排返回 400 `steering_not_supported`，并行批次不会中途打断。
- 事件：`agent_events` 新增 `steering_submitted` / `steering_applied`（含 `step`）/ `steering_withdrawn` / `steering_unapplied`；流式端点会把 `steering_applied` 实时推给客户端。

#### 图片附件（多模态输入）

聊天请求可通过 `image_attachments` 携带当前用户已上传的可信图片资产，让支持视觉的模型直接理解图片：

```json
{
  "message": "图里是什么？",
  "image_attachments": [
    {"asset_id": "9d2f...", "detail": "high"},
    {"asset_token": "<后端签发的资产令牌>"}
  ]
}
```

- **上传与引用**：先通过 `POST /api/assets`（multipart 字段 `file`）上传 PNG / JPEG / GIF / WebP（单文件上限 2MB），或复用此前上传的资产；每条附件必须且只能提供 `asset_id` 或 `asset_token`（`/api/assets/sign` 返回的 token；也接受完整 `/api/assets/<token>` URL 作为 `asset_token` 或 `url` 字段，以及 `asset://<id>`），不接受任意外部 URL。
- **服务端校验**：按用户归属读取资产（他人资产统一 `asset_not_found`），令牌校验签名/过期/归属（`invalid_asset_token`）；按 magic bytes 识别图片类型（`unsupported_image`）；单张不超过 `min(AGENT_IMAGE_MAX_BYTES, 2MB)`（`image_too_large`）；单条消息默认最多 4 张（`AGENT_CHAT_IMAGE_MAX_COUNT`，超出 `too_many_images`）。所有校验在创建会话/运行前完成，失败返回 400 且不留下运行记录。
- **模型输入**：服务端把图片编码为内联 `data:<mime>;base64,...`，在模型请求中转为 OpenAI 多模态内容块 `[{"type":"text","text":...},{"type":"image_url","image_url":{"url":"data:image/...;base64,...","detail":"auto|low|high"}}]`；没有图片时保持纯字符串 `content`，兼容只接受文本的模型。工作区/资产存储路径与 base64 不会出现在响应或历史中。
- **持久化与历史**：用户消息只持久化附件元数据 `[{asset_id, mime, size, detail}]`（不保存图片内容）；`GET .../messages` 原样返回该字段，前端按 `asset_id` 重新签名后展示。后续轮次会把历史中仍在的图片重新解析后随历史送回模型；资产已删除或失效时仅保留文本。
- **模型要求**：所选模型必须支持视觉输入；若模型配置后端返回 `supports_vision=false`，带图请求返回 400 `vision_not_supported`。前端 `/agents/chat` 输入框支持选择图片与粘贴图片、上传中禁用发送、发送前展示缩略图 chip，用户气泡与历史消息展示图片缩略图（仅信任后端签名 URL 或本地 blob 预览）。

#### 结构化输出校验

请求可声明助手最终输出必须符合的 JSON Schema，服务端将输出解析为结构化 JSON 并持久化：

- **声明方式**：`ChatBody.response_schema`（JSON Schema 对象，序列化后 ≤ 8KB）与可选 `structured_retries`（默认 1，范围 0..5）；也可在 `AgentSpec` 上声明 `response_schema` / `structured_retries`，请求字段按需覆盖。`response_schema` 语法非法、超限返回 400 `invalid_response_schema`；`structured_retries` 越界返回 400 `invalid_request`。
- **支持的 Schema 子集**：类型 `object/array/string/number/integer/boolean/null`、`required`、`properties`、`items`、`enum`、`additionalProperties`（布尔或子 schema）、本地 `$ref`、`allOf/anyOf/oneOf`，以及常见的 `minItems/maxItems/minLength/maxLength/minimum/maximum`；不引入第三方依赖。
- **网关参数**：运行时生成 OpenAI `response_format={"type":"json_schema","json_schema":{"name":"structured_output","schema":...,"strict":false}}`，在模型/供应商支持时随请求下发（模型配置后端返回 `supports_response_format=false` 时省略）；`ResilientGateway` 的重试与 fallback 透明保留该参数。
- **本地校验与纠正重试**：无论供应商是否原生支持 schema，服务端都会对最终助手文本做严格 JSON 解析（不接受 Markdown 代码块包裹）并校验 Schema。首次失败且仍有重试次数时，在本次运行内追加一条用户纠正指令消息（含校验错误与 Schema），再次调用模型；每次调用的用量与事件均保留，纠正消息在最终完成/失败后从图状态移除。模型输出工具调用时先照常执行工具，待最终无工具调用时再校验。
- **成功响应**：校验通过时返回并持久化 `structured_output`（解析后的 JSON 值）；同步响应体与 SSE `done` 帧均包含该字段，`GET .../messages` 在对应 assistant 消息上返回。
- **重试耗尽**：`stop_reason="structured_output_invalid"`（运行记录 `agent_runs.status` 使用同名终态），`reply` 为可读提示"模型输出不符合要求的 JSON Schema，未能生成结构化结果。"，`structured_output_error` 返回校验错误摘要（同步响应、SSE `done` 与运行 `metrics` 中均有），assistant 消息仍写入历史但 `structured_output` 为 `null`；不再生成标题/建议动作/memory/自动 checkpoint。流式运行中失败尝试的文本增量已下发且不回滚。
- **流式与模型要求**：流式请求与非流式共用同一校验/重试路径；流式 `done` 帧包含 `stop_reason` 与结构化字段。需要模型支持 JSON 输出约束时请选择对应能力模型；即使模型不支持原生 `response_format`，本地校验也会保证最终结果符合 Schema 或明确失败。

#### 输出安全与引用校验

所有对话（同步、流式、简历、编排子运行与异步任务复用同一运行管线）的最终回复在返回/落库前会经过输出安全流水线与引用校验，规则详见 [`agent-framework.md`](agent-framework.md#315-输出安全内容审核pii密钥脱敏与引用强制校验)：

- **输出脱敏与审核**：默认按类别脱敏 API Key（`sk-`/`ak_`/`Bearer`）、JWT、密码/密钥赋值、邮箱、手机号、中国身份证号与通过 Luhn 的银行卡号，占位符为 `[REDACTED_EMAIL]` / `[REDACTED_API_KEY]` 等；禁用词/模式与长度上限默认采用 `block`（回复替换为固定中文拒绝文案、`stop_reason` 仍为 `completed`），也可通过环境变量改为 `redact`（命中词替换为 `[REDACTED_BLOCKED]`）或 `warn`（仅记录）；可选外部审核端点支持 `open`/`closed` 失败模式。响应与 SSE `done` 会带 `output_safety: {blocked, action, redacted, categories, reasons, degraded?}`（无命中时省略）；历史消息 `reply`/`messages.content` 与事件 `assistant_message`/`tool_result` 只保存安全文本；拦截/脱敏会写 `output_blocked` / `output_redacted` 事件与 `agent_runs.metrics.output_safety`，拦截另写 `audit_logs`（`action="output.blocked"`）并计 `output_safety_total` 指标。
- **流式**：`delta` 在下发前经增量脱敏（密钥/PII 不会因分片泄漏），正常结束时 `delta` 拼接等于脱敏后的 `reply`；审核 `block` 只能在回复结束后判定，已下发的增量无法撤回，但 `done`/历史只保存拒绝文案（禁用词字面量在流式阶段即替换为 `[REDACTED_BLOCKED]`，正则禁用模式仅最终生效）。
- **引用校验**：`AGENT_CITATIONS_MODE` 默认 `warn`；本轮使用知识库/联网搜索工具返回来源、或请求 `require_citations: true` / agent 声明 `require_citations` 时执行。响应与 `done` 带 `citations: {required, ok, missing, cited, sources, retried}`（同时写入 `agent_runs.metrics.citations`）；未通过时写 `citations_missing` 事件并计 `citation_checks_total` 指标。`warn` 不改回复；`strict` 先追加纠正指令重试一次，仍缺失则在回复末尾追加固定提示（结构化输出模式不追加）。请求 `require_citations: false` 可对单次请求关闭自动校验。

#### 会话用量

`GET /api/agents/<name>/chat/<sid>/usage` 聚合会话内所有运行：

| 字段 | 说明 |
|---|---|
| `prompt_tokens` / `completion_tokens` / `total_tokens` | 输入/输出/总 token |
| `cache_hit_tokens` / `cache_miss_tokens` / `cache_write_tokens` | 供应商上报的缓存命中/未命中/写入 token；未上报时为 0 |
| `cache_hit_rate` | 命中率：`hit/(hit+miss)`；缺少 miss 时用 `hit/prompt_tokens`；都不可计算时省略 |
| `latency_ms` / `llm_calls` / `runs` | 耗时、模型调用次数、运行数 |
| `cache_reset_reasons` | 缓存重置原因计数：`compression` / `memory_changed` / `prefix_changed` / `model_changed` / `provider_changed` |

缓存能力按供应商/模型分类：DeepSeek 与已确认的 OpenAI 兼容模型为自动前缀缓存；GLM / 自定义默认 `unknown`，不发送未经验证的缓存参数。Anthropic 等需显式创建缓存的供应商本次不启用。

#### 消息反馈与评测导出

登录用户可对自己的会话中 `role == "assistant"` 的消息点赞/点踩并附可选备注，每个用户对同一条消息只有一条反馈（再次 PUT 覆盖 rating/comment，`updated_at` 刷新）；DELETE 幂等撤回。会话归属、会话 `kind == <name>`、消息属于该会话且为 assistant 任一不满足统一返回 404；`rating` 非 `up`/`down` 或 `comment` 超过 1000 字符返回 400。聊天页 `/agents/<name>` 与简历页 `agent=resume` 共用同一路径，GET 消息历史对每条 assistant 消息返回当前用户视角的 `feedback` 对象（其他角色不带该字段）；前端消息气泡据此展示 👍/👎 与备注输入。

管理员导出 `GET /api/admin/feedback/export`（`get_admin_user`，非管理员 403）按 `created_at` 升序、同时间按 `id` 升序输出 NDJSON（无数据返回空 body），每行一个评测用例：

```json
{
  "id": "feedback-45",
  "kind": "agent",
  "agent": "chat",
  "input": {"messages": [{"role": "user", "content": "问题一"}, {"role": "assistant", "content": "回答一"}, {"role": "user", "content": "问题二"}]},
  "expected": null,
  "metadata": {
    "source": "feedback",
    "rating": "down",
    "comment": "答案引用了错误文档",
    "session_id": "...",
    "message_id": 123,
    "feedback_id": 45,
    "created_at": "2026-12-21T12:00:00+00:00",
    "bad_answer": "回答二"
  }
}
```

`input.messages` 只包含被反馈 assistant 消息之前的 user/assistant 历史（截止到触发该回答的 user 消息，不含错误回答本身）；被反馈回答文本放在 `metadata.bad_answer`，便于评测 harness 重放同一输入并比较新回答。导出不包含 reasoning、技能快照、工具参数或令牌等敏感/非对话字段。`rating` 仅允许 `up`/`down`，`from`/`to` 非法或 `to <= from` 返回 400。

管理员页面 `/feedback-regression` 直接消费该导出，在浏览器中裁剪 `input.messages`、填写参考答案并选择确定性规则（`equals` / `contains` / `regex`），本地实时判定旧回答与参考答案：仅当旧回答失败且参考答案通过时允许下载带 `expected` 的 JSONL（同时保留 `metadata.bad_answer`，并写入 `metadata.reference_answer` / `metadata.regression_rule`）。后端原始导出接口仍按上述格式返回 `expected: null`，不落库保存人工编辑后的用例。

#### 提示词版本化与 A/B 实验

每个 agent（`chat`/`resume`/`general`/`planner`/`executor`/`planning` 等注册表内启用的 agent）可维护多份 system prompt 版本，版本号按 agent 从 1 自增，同一 `(agent_name, version)` 唯一；同一 agent 最多一个 `published` 版本、最多一个 `active` 实验（数据库部分唯一索引兜底）。

- **版本状态**：`draft` → `published` → `archived`。新建为 `draft`（可 `PATCH` 正文/`label`/`notes`，可 `DELETE`）；`published`/`archived` 不可编辑或删除（409 `version_not_draft`）。发布目标版本时当前发布版本自动转 `archived`，并自动停止该 agent 的 active 实验；回滚等价于重新发布历史版本（`POST .../versions/<version>/rollback` 或 `POST .../rollback`）。
- **版本对象**：`{id, agent_name, version, system_prompt, status, notes, label, created_by, created_at, published_at, archived_at}`；`created_by` 为创建者 user id，时间戳为 ISO 8601。
- **实验状态**：`draft` → `active` → `stopped`；`draft`/`stopped` 可 `PATCH`/`DELETE`，`active` 不可修改/删除（409 `experiment_active`），需先 `stop`。启动时校验：两个变体版本存在、属于同一 agent、均非 `draft`（必须是已发布过的 `published`/`archived` 版本）、互不相同；`traffic_b_percent` 为 `0..100` 整数；同一 agent 已有 active 时返回 409 `experiment_active_exists`。创建/修改草稿也做同样校验（非法 400 `invalid_request`）。
- **实验对象**：`{id, agent_name, name, variant_a_version_id, variant_b_version_id, variant_a_version, variant_b_version, traffic_b_percent, status, created_by, created_at, updated_at}`。
- **运行时优先级与分组**：有 active 实验时按 `sha256("<experiment_id>:<session_id 或 user:<user_id>>")` 取 8 字节大端整数对 100 取模，小于 `traffic_b_percent` 进入变体 B，否则 A；同一会话在同一实验内稳定命中同一变体（会话优先，缺失时退回用户 id）。无 active 实验且存在 `published` 版本时使用该版本；否则回退 preset `AgentSpec.system_prompt`。解析在 workspace/knowledge/skills/web_search 提示词拼接与安全策略之前完成，既有组装顺序不变。
- **可观测性**：每次运行的 `agent_runs.metrics` 与 `AgentResult.diagnostics` 记录 `prompt_source`（`preset`/`published`/`experiment`）、`prompt_version_id`、`prompt_version`、`prompt_variant`（`a`/`b`，仅实验）、`prompt_experiment_id`、`prompt_experiment_name`；数据库读取失败时记录 `prompt_fallback_reason="db_error"` 并降级 preset（fail-open，记 warning 日志，不阻塞对话）。
- **缓存**：解析快照按 agent 在进程内缓存（默认 TTL 5 秒）；通过管理 API 发布/回滚/实验启停后立即失效对应 agent 缓存。多 worker 部署下其他进程最迟在 TTL 后看到变更；直接改库不会触发其他进程失效。
- **权限**：`/api/admin/prompts*` 仅管理员（非管理员 403）；`/api/prompts`、`/api/prompts/<agent_name>` 登录用户可读，仅返回元数据（版本号/标签/状态/时间，不含 `system_prompt` 正文）。
- **Web Console**：管理员菜单新增「提示词版本」页 `/prompts`（`meta.admin`），按 agent 管理草稿/发布/回滚与实验启停。

#### 会话搜索、导出与只读分享（变更 K）

**会话搜索 `GET /api/sessions/search`**

- 认证：登录令牌或服务 API Key（`chat` 作用域，路径前缀 `/api/sessions` 归入 `chat`）。
- 访问范围：当前用户拥有的工作区 + `workspace_members`（viewer/editor）加入的共享工作区中的会话；admin 不因角色获得隐式访问。非成员会话不会出现在结果或 `total` 中。
- 参数：`q` 必填（trim 后 1..200 字符；空、全空白、超长返回 400 `invalid_query`）；`workspace_id` 可选（过滤到指定工作区，无访问时结果为空而非 404）；`agent` 可选（已注册 agent 名，否则 400 `invalid_agent`）；`from`/`to` 可选 ISO 8601，按会话 `updated_at` 过滤 `[from, to)`，非法或 `to <= from` 返回 400；`limit` 1..50 默认 20、`offset` >=0（越界由 FastAPI 返回 422）。
- 匹配：标题（`sessions.title`）或消息内容（`messages.content`）不区分大小写的 `ILIKE`；查询中的 `%`、`_`、`\` 按字面转义，不依赖额外全文索引扩展。
- 排序：标题命中优先（`title_matched`），其次 `updated_at desc`、`session_id asc`。`total` 是分页前命中总数。
- 响应：`{"items": [...], "total": n, "limit": 20, "offset": 0, "query": "..."}`；每项：
  - `session_id` / `agent` / `workspace_id` / `title` / `updated_at`；
  - `title` 优先已存标题，缺失回退首条 user 消息（压缩空白截断 80 字符）；
  - `snippet`：首条命中消息中围绕首个命中的上下文（约 60 字符半径、最长 280 字符、纯文本，清理控制/双向/零宽字符并复用 `redact_secrets`）；仅标题命中时取标题；
  - `match_count`：命中消息条数 + 标题命中（1）。
- 空查询选择：**返回 400 `invalid_query`**（不返回全量最近会话），避免侧栏误触发大范围扫描。

**会话导出 `GET /api/agents/<name>/chat/<sid>/export`**

- 权限：viewer 及以上（含共享工作区成员）只读导出；无访问/不存在/agent kind 不匹配 404；`resume` 会话使用同一路径（`agent_name=resume`）。
- `format` 取 `md`（默认）或 `json`，其他值 400 `invalid_format`。响应为附件下载，`Content-Disposition: attachment; filename="agent-hub-<agent>-<sid8>.<md|json>"`（文件名仅安全 ASCII 字符）。
- Markdown：标题、会话元数据、user/assistant 消息正文、可选「思考过程」、可选结构化输出、当前用户反馈、参考来源、工具与事件摘要。
- JSON：`{"session": {session_id, agent, workspace_id, title, created_at, updated_at}, "exported_at", "messages": [...], "events": [...]}`。`messages` 仅含 user/assistant；assistant 可带 `reasoning`、`structured_output`、`feedback`（仅当前用户视角）、`citations`。`events` 汇总 `tool_call` / `tool_result` / `approval_requested` / `approval_resolved` / `error` / `handoff` 与工具消息摘要（工具参数/结果截断为脱敏摘要）。
- 脱敏：消息、思考、反馈备注、结构化输出和事件摘要统一复用 `redact_secrets`（Bearer/Authorization、`sk-...`、键值对密钥、中文“密码/令牌”等）；不包含审批令牌或运行内部加密字段。

**只读分享链接**

- 数据表 `session_share_links`（Alembic revision `f2b3c4d5e6a7`，基于 `e1f2a3b4c5d6`）：`id` 自增、`session_id` 外键 `sessions.session_id ON DELETE CASCADE`、`created_by`、`token_hash` 唯一、`expires_at`/`revoked_at` 可空、`created_at`。令牌为 `secrets.token_urlsafe(32)`，库中仅存 SHA-256 哈希。
- 创建 `POST .../share-links`：需要 editor 及以上（owner 含在内）；body `{"expires_in_hours"?: 1..720 | null}`（非法 400 `invalid_request`，省略/null 表示永不过期）。响应返回**一次性**明文 `token` 与 `url`（`/shared/<token>`），以及 `id/session_id/created_by/created_at/expires_at/revoked_at/active`。列表与后续接口只返回脱敏视图，不返回明文或哈希。
- 列表 `GET .../share-links`：viewer+ 可读，按 `created_at desc, id desc` 排序；默认仅返回未撤销链接，`?include_revoked=true` 额外返回已撤销记录；两种视图都只返回脱敏字段与 `active` 状态（已过期链接 `active=false`）。
- 撤销 `DELETE .../share-links/<id>`：editor+；幂等设置 `revoked_at`；不存在或不属于该会话 404。
- 公开访问 `GET /api/shared/sessions/<token>`：**无鉴权**，按令牌哈希查找并 `hmac.compare_digest` 校验；有效时返回：
  ```json
  {
    "session": {"title": "...", "agent": "chat", "created_at": "...", "updated_at": "..."},
    "title": "...",
    "agent": "chat",
    "created_at": "...",
    "updated_at": "...",
    "expires_at": null,
    "messages": [
      {"role": "user", "content": "...", "created_at": "..."},
      {"role": "assistant", "content": "...", "created_at": "...",
       "citations": [{"index": 1, "filename": "...", "heading_path": "...", "seq": 1, "content": "...", "score": 0.9}]}
    ]
  }
  ```
  顶层 `title`/`agent`/`created_at`/`updated_at` 与 `session` 内字段一致，便于调用方直接读取。
  无效、已撤销、已过期或父会话已删除统一返回 404 `share_not_found`（不区分原因）。
- 隐私与权限口径：公开 transcript **只包含 user/assistant 的 `role/content/created_at` 与引用来源**；不包含 reasoning、工具消息、工具参数、审批细节、事件、指标、技能/图片附件元数据、工作区/用户/消息 id；正文与标题清理危险控制字符并复用 `redact_secrets`。链接是**持有者能力（bearer capability）**：创建时校验 editor+，之后工作区成员变化不会自动吊销已有链接，只能通过撤销、过期或删除会话（FK 级联）失效；创建/撤销需要登录用户或具备 `chat` 作用域的 API Key。

#### 异步与主动执行（定时任务、Webhook、批量运行）

定时任务、Webhook 与批量运行由 Agent Runtime 进程内的后台调度 worker 执行（`AGENT_SCHEDULER_ENABLED` 默认 `true`，轮询间隔 `AGENT_SCHEDULER_POLL_SECONDS` 默认 30 秒），无需单独起服务。所有管理接口（除 Webhook 触发端点外）都要求 Bearer JWT 且仅所有者可访问，跨用户统一 404；非法输入统一返回 400 `{detail:{code,message}}`。

- **定时任务**：`cron_expression` 为 5 字段标准 cron（`分 时 日 月 周`，UTC），支持 `*`、`*/n`、`a-b`、`a-b/n`、逗号列表与 `JAN-DEC`/`SUN-SAT` 缩写；星期 0/7 均为周日，日与周同时受限时取并集；不支持 `L/W/#` 与宏。语法非法或不可达（如 `0 0 31 2 *`）返回 400 `invalid_cron`。启用任务会计算下一次 `next_run_at`；更新 cron 或重新启用从当前时间重新起算，禁用后 `next_run_at` 为 `null`。每次触发都会新建一个会话（落到任务指定的工作区，缺省默认工作区）并复用与 `/chat` 相同的运行管线（事件、用量、checkpoint、memory）。
- **Webhook**：创建时生成 `whsec_` 前缀随机密钥，数据库只保存 SHA-256 哈希与前缀；明文只在创建响应出现一次，遗失需重建。触发端点 `POST /api/webhooks/<id>` 不要求 JWT，但必须带 `X-Webhook-Secret`；缺少/错误返回 401，未知、禁用或已撤销返回 404。触发只写入 `webhook_deliveries` 队列并立即返回 202，worker 领取后执行 agent；投递按 Webhook 每分钟计数限流（`AGENT_WEBHOOK_RATE_LIMIT_PER_MINUTE`，默认 60，超限 429 且带 `Retry-After: 60`）。
- **批量运行**：条目按批次顺序由 worker 串行执行，`session_id` 可让条目续写已有会话，`workspace_id` 校验归属；其余消息参数放在 `options`（响应中可见）。批次状态随条目汇总：全部完成 `completed`、全部失败/取消 `error`、混合终态 `partial`；条目错误不中断后续条目。
- **令牌有效期与鉴权**：三类异步执行在创建/更新时用调用者当前 JWT 向 Hub Server 申请**各自独立的** background refresh token（`/api/auth/background-token`），并与 access JWT 一起以 Fernet 密文保存（`AGENT_APPROVAL_TOKEN_KEY`，未设置回退 `JWT_SECRET`），执行前解密并重新调用 Hub Server `/api/auth/me` 校验用户（角色变更即时生效）。**access JWT 过期后**（Hub Server 默认 30 分钟），worker 会用该资源专属 refresh token 调 `/api/auth/refresh` 换新的一对，加密写回资源行后继续执行（行锁串行化多 worker 并发刷新）。若 refresh token 本身也失效/无法解密，记录错误码 `token_expired`（`scheduled_task_runs.error` / `webhook_deliveries.error` / `batch_items.error`）；鉴权服务不可达记录 `auth_unavailable`。旧版本创建且没有 refresh token 的资源仍按 `token_expired` 处理，PATCH 定时任务会补发新凭证。鉴权提供者抽象为 `app.state.auth_provider`，未来接入 API Key 时可直接替换。

#### 流式聊天

`POST /api/agents/<name>/chat/stream` 以 SSE 推送同一次运行。每帧为 `event: <name>\ndata: <json>\n\n`：

| 事件 | 数据 | 说明 |
|---|---|---|
| `meta` | `{run_id, session_id}` | 首个数据事件；新会话首 token 前即可据此取消 |
| `delta` | `{agent, text}` | 助手文本增量；下发前已做密钥/PII 增量脱敏；正常完成时拼接后等于脱敏后的 `reply`（最终审核 `block` 时 `done.reply` 为拒绝文案，已发增量不回滚） |
| `reasoning` | `{agent, text}` | 推理模型的思考内容增量；与正文 `delta` 严格分开 |
| `tool_status` | `{agent, tool, phase: "start"\|"end", ok?}` | 工具执行状态，`end` 帧带 `ok` |
| `usage` | `{prompt_tokens, completion_tokens, total_tokens, latency_ms, llm_calls, runs, cache_hit_tokens, cache_miss_tokens, cache_write_tokens, cache_hit_rate?, cache_reset_reasons, session_id}` | 每次模型调用结束后推送的会话累计用量快照；仅传输层事件，不写入事件表 |
| `approval` | `{run_id, session_id, status: "requires_approval", approval}` | 终止帧；用现有审批接口继续 |
| `done` | `{run_id, session_id, status: "completed", reply, reasoning, stop_reason, suggested_actions?, structured_output?, structured_output_error?, output_safety?, citations?}` | 终止帧（含 `stop_reason=structured_output_invalid` 的结构化输出失败）；`reasoning` 为完整思考内容；结构化字段见「结构化输出校验」，安全/引用字段见「输出安全与引用校验」 |
| `steering_applied` | `{session_id, run_id, agent, steering_id, content, step}` | 运行中补充要求在该步骤生效（同时落 `agent_events`） |
| `error` | `{code, message}` | 失败终止帧；已输出的文本不回滚 |

每 15 秒可能收到 `: ping` 注释心跳。`delta`、`reasoning`、`tool_status` 与 `usage` 不写入事件表；`steering_applied` 同时持久化到 `agent_events`；完整助手消息（含 `reasoning`）仍在结束时持久化一次，与同步端点一致。客户端断开视为取消。非推理模型不返回思考内容，`reasoning` 为空。

```bash
curl -N -X POST http://localhost:8080/api/agents/chat/chat/stream \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"message":"你好"}'
```

### 工作区接口

全部要求认证（登录令牌或服务 API Key）；工作区支持所有者 + 共享成员协作。所有者由
`workspaces.user_id` 隐式表示，成员表只保存 editor / viewer；成员列表统一把所有者以
`role="owner"` 返回。

角色矩阵：

| 能力 | owner | editor | viewer | 非成员 | admin |
|---|---|---|---|---|---|
| 读取工作区/会话/消息/文件/成员列表 | ✓ | ✓ | ✓ | 404 | 404（成员管理除外） |
| 创建/继续会话、上传/删除文件、改标题/资源/模型覆盖、取消运行、反馈 | ✓ | ✓ | 403 | 404 | 404 |
| 重命名/删除工作区、管理成员 | ✓ | 403 | 403 | 404 | 仅成员管理 ✓ |

非成员访问工作区或会话统一 404（不泄漏存在性）；角色不足返回 403 `workspace_forbidden`。
管理员可查看/管理任意工作区成员（`GET/POST/DELETE .../members`），但不因管理员角色获得
工作区会话/文件/重命名/删除的隐式访问（仍 404）。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/workspaces` | 工作区列表（自有 + 共享），含 `is_default`、`role(owner\|editor\|viewer)`、`session_count`、`bytes`、`file_count`；首次调用懒创建当前用户默认工作区 |
| POST | `/api/workspaces` | 创建 `{name}`；名称在用户内大小写不敏感唯一 |
| PATCH | `/api/workspaces/<id>` | 仅 owner：重命名 `{name}`（默认工作区也可改名） |
| DELETE | `/api/workspaces/<id>` | 仅 owner：永久删除，`confirm_name`（体或 query）必须匹配名称；默认工作区 409 |
| GET | `/api/workspaces/<id>/members` | 成员列表（owner、成员、admin 可读）：`[{user_id, role, created_at}]`，owner 置顶 |
| POST | `/api/workspaces/<id>/members` | 仅 owner/admin：`{user_id, role?}`，`role` 取 `editor`/`viewer`（缺省 viewer）；写入 `workspace.member_added` 审计日志。共享按整数 `user_id` 添加；当前无跨服务用户查询接口，不校验 Hub Server 中用户是否存在 |
| DELETE | `/api/workspaces/<id>/members/<user_id>` | 仅 owner/admin：移除成员；写入 `workspace.member_removed` 审计日志；不能移除所有者。也支持集合路径 `DELETE /api/workspaces/<id>/members`（JSON `{"user_id": n}` 或 query `?user_id=n`） |
| GET | `/api/workspaces/<id>/sessions?limit=&offset=` | 成员可读：工作区会话列表，按 `updated_at desc`；含 `agent`、`title`、`message_count`；`title` 优先为已存 AI 标题，缺失时回退首条用户消息 |
| GET | `/api/workspaces/<id>/files?path=&session_id=` | 成员可读：目录列表 `{entries, truncated, usage}`，目录在前、最多 500 项，默认根目录；普通根目录不返回 `pasted/`。请求 `pasted/` 时 `path` 可为 `pasted`、`pasted/<sid>` 或其子目录，必须带当前会话的 `session_id`，只返回 `pasted/<session_id>/` 下的内容 |
| POST | `/api/workspaces/<id>/files?path=&session_id=` | 仅 owner/editor：multipart `files` 上传一个或多个文件到 `path` 目录。上传到 `pasted/<session_id>/` 时必须带 `session_id` 且 `path` 前缀匹配；已存在同名文件返回 409 `file_exists`，不覆盖 |
| GET | `/api/workspaces/<id>/files/content?path=&session_id=` | 成员可读：下载文件（附 `Content-Disposition: attachment` + `nosniff`）；`pasted/` 路径必须带当前会话的 `session_id` 且前缀匹配，否则 404 |
| DELETE | `/api/workspaces/<id>/files?path=&recursive=&session_id=` | 仅 owner/editor：删除文件/目录；非空目录需 `recursive=true`，不允许删除工作区根；`pasted/` 路径必须带当前会话的 `session_id` 且前缀匹配，否则 404 |

工作区错误码：`workspace_not_found`（404）、`workspace_forbidden`（403）、`member_invalid`（400）、`member_exists`（400）、`member_not_found`（404）、`workspace_name_conflict`（400）、`workspace_name_invalid`（400）、`workspace_mismatch`（400）、`default_workspace_undeletable`（409）、`workspace_confirm_mismatch`（400）、`workspace_quota_exceeded`（413）、`workspace_path_invalid`（400）、`file_exists`（409）、`workspace_move_failed`（500）。错误体统一为 `{"detail": {"code": ..., "message": ...}}`。

补充约定：

- 共享工作区文件仍存放在所有者目录 `<workspace_root>/<owner_user_id>/workspaces/<workspace_id>`；
  成员通过权限校验后复用同一目录与 `pasted/<session_id>/`。会话归属按工作区判定：同一共享工作区的
  成员可读取/按角色操作其他成员创建的会话、事件、审批、checkpoint、上下文与会话引用；跨工作区仍隔离。
- 会话列表与元数据标题优先取 `sessions.title`（AI 生成或手动改名），为空时回退首条 user 消息的空白归一化截断，无消息时为“新会话”；会话按 `(workspace_id, updated_at)` 排序，标题不参与排序。移动会话不改变标题；自动生成使用 `WHERE title IS NULL` 条件写入，不覆盖已有/手动标题。
- 上传在流式落盘后于工作区行锁内做配额检查；超限删除临时文件并返回可读错误。
- 删除非默认工作区是永久的：级联会话/消息/运行/事件/checkpoint/审批/摘要与 LangGraph thread，DB 提交后删除工作区目录；目录删除失败只留下清理脚本可回收的孤儿。
- `pasted/<session_id>/` 是粘贴附件的会话私有目录：聊天 `file_refs`、文件列表/下载/删除/上传都必须携带匹配的会话 id，路径或会话不匹配统一 404（聊天 `file_refs` 返回 400 `invalid_file_ref`）；普通根目录列表不暴露该目录。会话创建前允许用 UUID 草稿 id 访问自己的 `pasted/<draft_session_id>/`；会话创建后按正常归属校验。
- 预创建后未发送的空会话、以及会话移动/删除后遗留的孤儿 `pasted/<session_id>/` 目录由 `scripts/cleanup_agent_data.py` 按 `AGENT_RETENTION_DAYS` 清理，命令见 [`operations.md`](operations.md)。

出错约定沿用上面的 401 / 502；DeepSeek 调用失败返回 502 `{"error": "llm_unavailable"}`；访问他人的会话或工作区一律 404（不区分“不存在”与“非本人”）。
