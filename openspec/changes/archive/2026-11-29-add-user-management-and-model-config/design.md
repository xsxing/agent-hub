# Design

## Context

- 现状：`agent-runtime/agent_runtime/deepseek.py` 模块级常量 `MODEL = "deepseek-chat"` + 单例 `DeepseekClient`（构造时读 `DEEPSEEK_API_KEY`，无 Key fail fast）；`app.config["DEEPSEEK"]` 存 callable，测试注入 fake 的契约是 `(messages, tools=None, temperature=0.3) -> (content, tool_calls)`。
- 管理员判定：`g.user["role"] == "admin"`；首个注册用户即 admin；`users` 表无需迁移。
- 已验证：DeepSeek `/models` 返回 `id/name/effort.supported_levels`（错误 Key → 401）；`reasoning_effort` 参数可用；`cryptography`（Fernet）已在依赖树内（mcp 的传递依赖），server 镜像无需加包。
- 前端已有 Pinia auth store（`user.role`）、路由守卫、顶栏。

## Goals / Non-Goals

**Goals:**
- 管理员页面化管用户；模型配置存库、页面可改、供应商接口拉模型列表（填了 Key 才能拉）。
- 会话级模型/思考等级覆盖，新建会话回退全局；全局配置立即生效，无需重启。
- API key 加密落库，任何接口不回传完整 Key。

**Non-Goals:**
- 不做多用户各自的 Key（本期内全局一份）；不做 Key 轮换审计、用量统计。
- 不支持非 OpenAI 兼容协议的供应商（provider 固定 openai-compatible，仅 base_url 不同）。
- 不改前端聊天/简历页的交互骨架（模型切换只加控件）。

## Decisions

### 1. 用户管理（Hub Server新增 admin blueprint）
- `hub-server/hub_server/admin.py`：`GET /api/admin/users`、`PATCH /api/admin/users/<id>/role`、`DELETE /api/admin/users/<id>`。
- 鉴权复用现有 JWT；blueprint 内 `before_request` 统一校验 `g.user["role"] == "admin"`，否则 403 `{"error": "forbidden"}`。
- 自我保护与最后管理员保护在服务层实现（改自己/删自己 400；降级或删除"最后一个 admin"400——用 `count(admin)==1 and target is that admin` 判定）。
- 删除用户：数据库外键已有 `ON DELETE CASCADE`（sessions/messages 不在Hub Server……注意：会话在Agent Runtime的库！）。**跨库级联**：Hub Server删用户后，agent 侧会话成为孤儿——处理方式：Agent Runtime的会话表加 `ON DELETE` 不可行（跨库），采用"Hub Server删除事件由 agent 侧在读取时失效"：session 的 `user_id` 已不存在，`_owned_session` 查不到用户即 404，孤儿行由新增的清理逻辑（agent 启动时删除 `user_id` 不存在于Hub Server库的会话）兜底。简历在Hub Server库内，天然级联。**修正**：Hub Server删除用户时同步删除该Hub Server库内的 refresh_tokens/orders/resumes（级联），agent 库孤儿会话由启动清理兜底。

### 2. API key 加密存储
- Fernet 对称加密；密钥从 `JWT_SECRET` 的 SHA-256 派生（`base64.urlsafe_b64encode(sha256(secret))`），不新增配置项。JWT_SECRET 变更 = 旧 Key 解不开 → 配置视为未设置并回退环境变量（错误处理里区分"解密失败"与"未设置"，日志提示重新保存配置）。
- 读取脱敏：`sk-1****`（前 4 位 + 4 星）；`PATCH` 语义：api_key 字段为空字符串/缺省 = 保持旧值。
- `model_configs` 单例行（id=1）：`base_url, api_key_cipher, model, reasoning_effort, updated_at`。Hub Server Alembic 新迁移。

### 3. 模型列表拉取（测试连接）
- 端点 `POST /api/admin/model-config/test`：body `{base_url, api_key?}`（api_key 缺省用已存的解密值）；服务端用 `openai` SDK（或直接 requests）请求 `{base_url}/models`，超时 10s。
- 401 → `{"error": "invalid_key", "message": "密钥无效或无权限"}`；网络错误 → 502 `mcp_unavailable` 风格中文提示。
- 成功返回 `[{id, name?, effort_levels?}]`（`effort` 字段是供应商扩展，缺失时 `effort_levels` 为 null，前端退化为固定 low/high/max 三档）。
- 前端：未填 Key 时按钮禁用（spec 场景"未填 Key"）。

### 4. agent 运行时读取配置（关键重构）
- `deepseek.py` 重构：`DeepseekClient.__init__(api_key, base_url)` 不变；`chat()` 增加关键字参数 `model=MODEL, reasoning_effort=None`；`reasoning_effort` 非空时放进 `kwargs`（OpenAI 兼容 `reasoning_effort` 字段）。
- 新模块 `agent-runtime/agent_runtime/model_config.py`：`resolve(session_override=None) -> EffectiveConfig(dataclass: client, model, reasoning_effort)`——从Tool Bridge转发读全局配置（见下），合并会话覆盖。无配置 → 环境变量回退。**不再用模块级单例**：每次请求构造 `openai.OpenAI` 客户端（openai SDK 客户端构造廉价，无网络调用；连接池由 httpx2 内部管理）。
- **配置读取链路**：agent 不直连Hub Server——沿用"Agent Runtime是Tool Bridge消费者"的架构，Tool Bridge新增转发 `GET /api/tools/model-config`（非工具，普通转发端点）→ Hub Server `GET /api/model-config/resolve`（agent 服务账号？）。**简化裁定**：Hub Server新增内部端点 `GET /api/model-config/current`，要求 Bearer（任意有效用户可读，不含 api_key 明文——返回解密后的 key 会泄漏给 agent 进程内存，这是必要的：agent 要用它调 LLM；但不进日志、不进响应缓存）。Tool Bridge转发该端点（新增一个通用转发或专用函数）。
- 现有 `app.config["DEEPSEEK"]` callable 契约**保留**（测试注入 fake 不变）：生产路径改为 `deepseek_callable(messages, tools, temperature)` 内部调 `model_config.resolve(session)`——通过闭包/`flask.g` 拿当前会话覆盖。fake 注入路径不受影响。

### 5. 会话级覆盖
- `sessions` 表加两列：`model_override TEXT NULL`、`effort_override TEXT NULL`（agent 侧 Alembic 新迁移）。
- API：`PATCH /api/chat/<sid>/model-config` 与 resume 同形（body `{model?, reasoning_effort?}`，任一可为 null=清除覆盖）；`GET` 返回当前生效配置（全局 + 会话合并）供页面回显。
- 前端：聊天/简历页头部加轻量控件（模型下拉 + 思考等级下拉，选项来自管理页拉取过的模型列表——非管理员用户也能看列表？**裁定**：会话切换控件只对"已保存过全局配置"的情况显示选项；选项列表通过新端点 `GET /api/model-config/options`（登录用户可用，返回 model 列表与 effort 等级，不含 key）获取，无配置时隐藏控件）。

### 6. 前端页面
- `/settings`（管理员）：配置表单 + 测试连接/拉取模型 + 保存。
- `/users`（管理员）：用户表格 + 角色下拉 + 删除按钮（confirm）。
- 顶栏：`user.role === "admin"` 显示入口；路由守卫 `meta: {admin: true}`。
- ChatView/ResumeView 头部：模型/思考等级切换控件（非管理员仅展示，不可改全局）。

## Risks / Trade-offs

- **跨库孤儿会话**：Hub Server删用户后 agent 库的会话残留，靠启动清理兜底（低频场景，可接受）。
- **Fernet 密钥绑定 JWT_SECRET**：轮换 JWT_SECRET 需重新保存模型配置（日志会提示）——文档写明。
- **每次请求构造 OpenAI 客户端**：开销可忽略（无网络 I/O）；换取配置即时生效与测试友好。
- **agent 经Tool Bridge转发读配置**：多一跳，但守住架构叙事；转发端点缓存 5 秒（内存）以减少每请求一次的额外调用。
- **reasoning_effort 兼容性**：非 DeepSeek 供应商可能不认识该参数——发送前仅当配置非空才带；若供应商报 400，错误按现有 DeepseekError("api") 透出。

## 实施中发现的语义变化（需知会）

- **启动不再 fail fast**：原实现 `create_app()` 时无 `DEEPSEEK_API_KEY` 即抛 `RuntimeError`。模型配置改为"页面可配、存库、运行期生效"后，启动时无 Key 是合法状态（用户随后在 /settings 保存）。改为惰性检查：首次 LLM 请求时若无任何配置，`model_config.merge` 抛 `ModelConfigError(kind="api")` → 经 `DeepseekError` → `502 {"error": "llm_unavailable"}`。
  对应测试 `test_create_app_fails_fast_without_api_key` 改写为 `test_create_app_starts_without_api_key_config_checked_lazily`。

## 最终审查裁决（2026-11-27）

- **模型列表持久化**：原设计只把管理员拉到的模型列表放 Pinia（本次 SPA 会话有效）。审查指出这样非管理员/刷新后只剩一个模型可选项，不满足"选项来自已拉取的模型列表"。已改为在测试连接成功时持久化到 `model_configs.model_options`，`GET /api/model-config/options` 对所有登录用户返回完整列表；Pinia 保留为当前会话的即时副本。
- **内部配置端点的信任边界**：`GET /api/model-config/current` 返回解密后的 Key，只供Tool Bridge转发、agent 进程读取。它要求有效用户令牌，但**不是浏览器接口**；vite/nginx 只暴露 `/api/model-config/options`，compose 也不发布 Hub Server / Tool Bridge 端口。spec 中"API 响应永不回传完整 key"按**用户/管理页面可见的响应**理解；内部端点不在此范围。若将来把后端端口暴露给不受信网络，必须给该端点加服务间凭证。
- **跨库会话不物理删除（已知限制）**：Hub Server删除用户后，agent 库的 sessions/messages 仍在（跨库无法用外键级联），但该用户令牌立即失效、会话不可访问。物理清理需要Hub Server → agent 的服务间凭证/事件，本变更未实现；UI 删除确认文案已按实际范围表述。代价：删除用户后其聊天内容在 agent 库保留，直到运维清理。
