# 自动化后台凭证自动刷新设计

- 日期：2026-12-22
- 范围：定时任务 / Webhook / 批量运行保存的用户 JWT 自动刷新

## 目标

- Hub Server 新增 `POST /api/auth/background-token`（需登录 JWT），为当前用户签发独立 refresh token（不消费现有 refresh token），返回 `{refresh_token, expires_in}`。
- Agent Runtime `scheduled_tasks` / `webhooks` / `batch_jobs` 增加可空 `encrypted_refresh_token` 列（迁移 `b5c6d7e8f9a0`，down_revision `a4b5c6d7e8f9`）。
- 创建/更新定时任务、创建 Webhook、创建批次时，用当前 access token 向 Hub Server 申请专属 refresh token，并与 access token 一起 Fernet 加密保存；调用方 API 不变。
- 调度 worker 执行前先校验 access token；遇到 401 且存在 refresh token 时，调用 `/api/auth/refresh` 换新的一对，写回对应资源行（行锁串行化多 worker 并发刷新），再用新 access token 执行。
- refresh token 无效/过期 → `token_expired`；鉴权服务不可达 → `auth_unavailable`；旧资源无 refresh token 保持原行为。

## 非目标

- 不将浏览器登录 refresh token 用于后台任务（避免轮换互踢）。
- 不自动延长/重签 API Key。
- 不改审批恢复令牌的 30 分钟内短期等待语义。

## 设计

### Hub Server

`hub_server/auth.py` 新增路由 `POST /api/auth/background-token`（status 201）：`Depends(get_current_user)` 获取用户，调用 `issue_refresh_token(session, user.id)` 返回 `{"refresh_token": raw, "expires_in": int(REFRESH_TTL.total_seconds())}`。

### Agent Runtime

- `agent_runtime/background_tokens.py`：
  - `BackgroundTokenError(kind: "auth"|"unavailable", message)`
  - `fetch_background_refresh_token(hub_server_url, access_token, *, client=None, timeout=10.0) -> str`
  - `refresh_token_pair(hub_server_url, refresh_token, *, client=None, timeout=10.0) -> tuple[str, str]`
  - 401/403/400 归类 auth；网络/其他状态/JSON 异常归类 unavailable。
- `automation_api.py`：`_require_encrypted_tokens(request) -> tuple[str, str]` 获取当前 access token，申请 background refresh token，分别加密返回；失败映射 401/502/503。更新 create_task / update_task / create_webhook / create_batch 调用与签名传递 `encrypted_refresh_token`。
- `scheduler.py`：
  - `_execute(..., owner_type, owner_id, encrypted_refresh_token)`；
  - 先 `provider.resolve_user(access)`；`TokenExpiredError` 且存在 refresh token 时调用 `_refresh_owner_credentials(owner_type, owner_id, fallback_refresh)`：
    - 在独立 DB session 中 `SELECT ... FOR UPDATE` 锁对应资源行，读取最新的加密 refresh token，调用 `refresh_token_pair`（Hub `POST /api/auth/refresh`），加密写回 access+refresh 并 commit，返回新 access token。
    - 若行不存在/无 refresh → `TokenExpiredError`；refresh 被拒 → `TokenExpiredError`；服务不可用 → `AuthServiceError`。
  - 使用新 access token 重新 `resolve_user` 并传给 `run_agent_turn`。
  - `claim_due_tasks` 返回包含 `encrypted_refresh_token`；webhook/batch 从行读取。
- 迁移 `b5c6d7e8f9a0_add_encrypted_refresh_token.py`：三表加可空 Text 列，downgrade 删除。

## 测试

- Hub：background-token 需登录；返回的 refresh token 可 `/api/auth/refresh` 换新，且不影响原登录 refresh token。
- Agent Runtime：创建任务/Webhook/批次保存 refresh token；scheduler 在 access 失效时用 refresh 自动刷新并写回新密文后成功执行；refresh 也失效 → token_expired；鉴权不可达 → auth_unavailable；并发/行锁路径不重复消费同一旧 refresh token（用顺序调用断言）；旧资源无 refresh token 仍 token_expired；迁移 roundtrip。
- 更新现有 expired-token 测试：清空 encrypted_refresh_token 后再断言 token_expired。
