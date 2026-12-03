# 受控图片资产（A 阶段）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让聊天里 agent 在工作区生成/保存的图片和简历照片安全地渲染出来，同时保持 DOMPurify 的严格边界。

**Architecture:** agent-runtime 统一负责图片资产（用户上传资产 + 工作区文件）的签名与读取；前端只把 `workspace:` / `asset://` 引用替换成短时签名 URL，再交给 marked + DOMPurify。简历照片通过 hub-server 的 `photo_asset_id` 持久化，聊天草稿在 `save_resume` 事件出现后自动关联。

**Tech Stack:** Python 3.11+ / FastAPI / SQLAlchemy / Alembic / pytest；Vue 3 / Vite / marked / DOMPurify / Node `node:test`；Docker Compose / nginx。

**Spec:** `docs/superpowers/specs/2026-12-03-trusted-image-assets-design.md`（执行者必须同时阅读）

## Global Constraints

- 只允许图片 MIME：`image/png`、`image/jpeg`、`image/webp`、`image/gif`；其余（含 SVG、HTML、文本）一律拒绝。
- 用户资产单文件 ≤ **2 MiB**；每用户最多 **50 个**、总计 **50 MiB**。
- 工作区图片单文件 ≤ `AGENT_IMAGE_MAX_BYTES`（默认 **5 MiB**）；工作区上传仍受原有单文件上限约束。
- 签名 URL TTL 默认 **600 秒**；`AGENT_ASSET_SIGNING_KEY` 为空时从 `JWT_SECRET` 派生。
- 聊天 assistant 只识别 `workspace:/相对路径` 和 `asset://<uuid>`；简历 Markdown 只识别 `asset://<uuid>`。
- 外部 `http(s)`、`data:`、`blob:`、相对路径、`style`、表单、iframe 继续禁止。
- `save_resume` 签名/行为不变；checkpoint 恢复不得清空 `photo_asset_id`。
- 所有后端测试用 `uv run pytest`；前端纯函数测试用 `node --test`，构建用 `npm run build`。
- 中文 UI/错误文案；不要引入新的前端框架或后端服务。

## Review Focus

1. 签名 token 被篡改/过期/跨用户/跨 workspace 时，必须 403/404 且不返回图片字节。
2. 工作区引用 `../`、绝对路径、越界符号链接、目录、非普通文件必须拒绝。
3. 伪造扩展名的 SVG/HTML/文本、MIME polyglot 必须被 magic bytes 拒绝；响应带 `nosniff`。
4. XSS：`src="javascript:..."`、`onerror`、`data:`、外部 URL 的 `<img>` 必须被 DOMPurify 移除；只允许 `/api/assets/<token>`。
5. 简历照片在 `save_resume` / checkpoint 恢复后仍保留；清空/替换/删除资产后预览正确降级。

## File Structure

**后端（agent-runtime）**

- Create: `agent-runtime/agent_runtime/assets/__init__.py` — 空包标记。
- Create: `agent-runtime/agent_runtime/assets/signing.py` — token 签名/校验、图片 magic bytes。
- Create: `agent-runtime/agent_runtime/assets/models.py` — `UserAsset` ORM。
- Create: `agent-runtime/agent_runtime/assets/service.py` — 资产 CRUD/配额/工作区引用校验。
- Create: `agent-runtime/agent_runtime/assets/api.py` — `/api/assets` 路由。
- Modify: `agent-runtime/agent_runtime/framework/config.py` — 新增 Settings 字段。
- Modify: `agent-runtime/agent_runtime/app.py` — include assets router、`POST /api/resume/{id}/photo`。
- Modify: `agent-runtime/agent_runtime/alembic/env.py` — 导入 assets.models。
- Create: `agent-runtime/agent_runtime/alembic/versions/<generated>_add_user_assets.py` — 迁移。

**后端（hub-server）**

- Modify: `hub-server/hub_server/models.py` — `Resume.photo_asset_id`、`as_dict`。
- Create: `hub-server/hub_server/internal.py` — `PATCH /internal/resumes/{id}/photo`。
- Modify: `hub-server/hub_server/app.py` — include internal router。
- Create: `hub-server/hub_server/alembic/versions/<generated>_add_resume_photo_asset.py` — 迁移。

**测试**

- Create: `tests/test_agent_asset_signing.py`
- Create: `tests/test_agent_assets_service.py`
- Create: `tests/test_agent_assets_api.py`
- Create: `tests/test_hub_resume_photo.py`
- Create: `tests/test_agent_resume_photo_endpoint.py`
- Create: `tests/test_agent_prompts_images.py`

**前端**

- Create: `web-console/src/trustedImages.js` — 纯函数（提取/重写/校验/事件扫描）。
- Create: `web-console/src/trustedImages.test.js` — `node:test`。
- Create: `web-console/src/api/assets.js` — 上传/签名/删除/设置简历照片。
- Create: `web-console/src/components/MarkdownView.vue` — 异步签名 + 渲染。
- Modify: `web-console/src/markdown.js` — 允许受控 `img`，加 hook。
- Modify: `web-console/src/components/MessageBubble.vue` — 改用 MarkdownView。
- Modify: `web-console/src/components/AgentChat.vue` — 传 workspace id。
- Modify: `web-console/src/components/ResumePreview.vue` — MarkdownView + 照片。
- Modify: `web-console/src/views/ResumeView.vue` — 照片上传/暂存/事件关联。
- Modify: `web-console/src/composables/useConversation.js` — `onRunCompleted` 回调。
- Modify: `web-console/src/api/agent.js` — `setResumePhoto` 转发。
- Modify: `web-console/package.json` — `test` 脚本。

**其他**

- Modify: `sandbox/pyproject.toml` — 加 `pillow`。
- Modify: `sandbox/requirements.txt` — 由 `scripts/requirements.sh` 重新生成。
- Modify: `gateway/nginx/default.conf.template` — `Referrer-Policy: no-referrer`。
- Modify: `README.md` — 更新“已知限制”里的图片说明。
- Modify: `agent-runtime/agent_runtime/framework/presets/chat.py`、`general.py`、`resume.py` — 图片引用指令。

---

### Task 1: 签名、MIME 与 Settings

**Files:**
- Create: `agent-runtime/agent_runtime/assets/__init__.py`
- Create: `agent-runtime/agent_runtime/assets/signing.py`
- Modify: `agent-runtime/agent_runtime/framework/config.py`
- Test: `tests/test_agent_asset_signing.py`

**Interfaces:**
- Produces:
  - `class AssetTokenError(ValueError)`，属性 `reason: str`，取值 `"malformed" | "bad_signature" | "expired"`。
  - `derive_signing_key(jwt_secret: str) -> str`
  - `sign_asset_token(payload: dict[str, Any], key: str, ttl_seconds: int) -> str`
  - `verify_asset_token(token: str, key: str) -> dict[str, Any]`（失败抛 `AssetTokenError`）
  - `sniff_image_mime(data: bytes) -> str | None`（返回 `image/png|image/jpeg|image/webp|image/gif`）
  - Settings 新字段：`asset_signing_key: str`、`asset_url_ttl: int = 600`、`image_max_bytes: int = 5 * 1024 * 1024`、`asset_max_count: int = 50`、`asset_max_bytes: int = 50 * 1024 * 1024`。

- [ ] **Step 1: 写失败测试**

```python
# tests/test_agent_asset_signing.py
import time
import pytest
from agent_runtime.assets.signing import (
    AssetTokenError,
    derive_signing_key,
    sign_asset_token,
    verify_asset_token,
    sniff_image_mime,
)


def test_token_roundtrip():
    key = derive_signing_key("jwt-secret")
    token = sign_asset_token({"uid": 7}, key, 60)
    assert verify_asset_token(token, key)["uid"] == 7


def test_tampered_token_rejected():
    key = derive_signing_key("jwt-secret")
    token = sign_asset_token({"uid": 7}, key, 60)
    with pytest.raises(AssetTokenError) as exc:
        verify_asset_token(token[:-2] + "xx", key)
    assert exc.value.reason == "bad_signature"


def test_expired_token_rejected():
    key = derive_signing_key("jwt-secret")
    token = sign_asset_token({"uid": 7}, key, -1)
    with pytest.raises(AssetTokenError) as exc:
        verify_asset_token(token, key)
    assert exc.value.reason == "expired"


def test_sniff_image_mime_accepts_known_formats():
    assert sniff_image_mime(b"\x89PNG\r\n\x1a\n" + b"0") == "image/png"
    assert sniff_image_mime(b"\xff\xd8\xff\xe0" + b"0") == "image/jpeg"
    assert sniff_image_mime(b"GIF89a" + b"0") == "image/gif"
    assert sniff_image_mime(b"RIFF\x00\x00\x00\x00WEBP" + b"0") == "image/webp"


def test_sniff_image_mime_rejects_svg_html_text():
    assert sniff_image_mime(b"<svg xmlns='http://www.w3.org/2000/svg'></svg>") is None
    assert sniff_image_mime(b"<html></html>") is None
    assert sniff_image_mime(b"hello") is None
```

- [ ] **Step 2: 运行并确认失败**

Run: `uv run pytest tests/test_agent_asset_signing.py -v`
Expected: FAIL（`ModuleNotFoundError: agent_runtime.assets`）

- [ ] **Step 3: 实现**

`signing.py` 约定：
- `sign_asset_token` 写入 `exp = int(time.time()) + ttl_seconds`（覆盖 payload 里的同名字段）。
- 原文 `body = base64url(json.dumps(payload, sort_keys=True, separators=(",", ":")))`
- 签名 `sig = base64url(hmac_sha256(key, body).digest())`
- token `f"{body}.{sig}"`
- `verify` 先校验两段/base64/json，再用 `hmac.compare_digest`；最后检查 `exp`（epoch 秒）未过期。
- `derive_signing_key` 用 `hmac_sha256(jwt_secret, b"agent-hub-asset-url-v1")` 的 hex。
- `sniff_image_mime` 按上面的 magic bytes；WEBP 需 `data[:4] == b"RIFF"` 且 `data[8:12] == b"WEBP"`。

`config.py` 的 `Settings` 加字段，`from_env()` 读取：
`AGENT_ASSET_SIGNING_KEY`、`AGENT_ASSET_URL_TTL`、`AGENT_IMAGE_MAX_BYTES`、`AGENT_ASSET_MAX_COUNT`、`AGENT_ASSET_MAX_BYTES`。
若 `asset_signing_key` 为空，用 `derive_signing_key(os.environ.get("JWT_SECRET", ""))` 填充。

- [ ] **Step 4: 运行并确认通过**

Run: `uv run pytest tests/test_agent_asset_signing.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add agent-runtime/agent_runtime/assets agent-runtime/agent_runtime/framework/config.py tests/test_agent_asset_signing.py
git commit -m "feat(assets): add signing, image sniffing and settings"
```

---

### Task 2: UserAsset 模型、迁移与 service

**Files:**
- Create: `agent-runtime/agent_runtime/assets/models.py`
- Create: `agent-runtime/agent_runtime/assets/service.py`
- Modify: `agent-runtime/agent_runtime/alembic/env.py`
- Create: `agent-runtime/agent_runtime/alembic/versions/<generated>_add_user_assets.py`
- Test: `tests/test_agent_assets_service.py`

**Interfaces:**
- Consumes: `sniff_image_mime`（Task 1）、`Settings` 新字段。
- Produces:
  - `class UserAsset(Base)`，表 `user_assets`：`id: str`（`uuid4` 字符串）、`user_id: int`、`filename: str`、`mime: str`、`size: int`、`content: bytes`、`created_at`。
  - `class AssetError(ValueError)`，属性 `code: str`；子类 `AssetTooLarge`、`AssetQuotaExceeded`。
  - `ASSET_MAX_FILE_BYTES = 2 * 1024 * 1024`
  - `async def create_asset(session, *, user_id: int, filename: str, data: bytes, settings: Settings) -> UserAsset`
  - `async def get_asset(session, asset_id: str, *, user_id: int) -> UserAsset | None`
  - `async def delete_asset(session, asset_id: str, *, user_id: int) -> bool`
  - `async def user_usage(session, user_id: int) -> tuple[int, int]`（count, bytes）

- [ ] **Step 1: 写失败测试**

```python
# tests/test_agent_assets_service.py
import pytest
from agent_runtime.assets.service import (
    AssetError,
    AssetQuotaExceeded,
    AssetTooLarge,
    create_asset,
    delete_asset,
    get_asset,
    user_usage,
)
from agent_runtime.framework.config import Settings

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


async def test_create_asset_stores_mime_and_size(agent_db):
    row = await create_asset(agent_db, user_id=1, filename="a.png", data=PNG, settings=Settings())
    await agent_db.commit()
    assert row.mime == "image/png"
    assert row.size == len(PNG)
    assert (await get_asset(agent_db, row.id, user_id=1)).id == row.id


async def test_rejects_non_image(agent_db):
    with pytest.raises(AssetError):
        await create_asset(
            agent_db, user_id=1, filename="a.svg", data=b"<svg/>", settings=Settings()
        )


async def test_rejects_oversize(agent_db):
    with pytest.raises(AssetTooLarge):
        await create_asset(
            agent_db,
            user_id=1,
            filename="a.png",
            data=PNG + b"0" * (2 * 1024 * 1024),
            settings=Settings(),
        )


async def test_quota_and_ownership(agent_db):
    settings = Settings(asset_max_count=1, asset_max_bytes=10 * 1024 * 1024)
    row = await create_asset(agent_db, user_id=1, filename="a.png", data=PNG, settings=settings)
    await agent_db.commit()
    with pytest.raises(AssetQuotaExceeded):
        await create_asset(agent_db, user_id=1, filename="b.png", data=PNG, settings=settings)
    assert await get_asset(agent_db, row.id, user_id=2) is None
    assert await delete_asset(agent_db, row.id, user_id=1) is True
    await agent_db.commit()
    assert await get_asset(agent_db, row.id, user_id=1) is None
```

- [ ] **Step 2: 运行并确认失败**

Run: `uv run pytest tests/test_agent_assets_service.py -v`
Expected: FAIL（模型/服务不存在）

- [ ] **Step 3: 实现模型、service 与迁移**

- `models.py` 用 `Text`/`Integer`/`LargeBinary`/`DateTime(timezone=True)`；`user_id` 建索引。
- `create_asset`：先 `sniff_image_mime`，再检查 `len(data) <= ASSET_MAX_FILE_BYTES`，再查 `user_usage` 配额，最后 `UserAsset(id=str(uuid.uuid4()), ...)` 加入 session 并 flush。
- `env.py` 加 `from agent_runtime.assets import models as asset_models  # noqa: F401`。
- 生成迁移：`uv run alembic -c agent-runtime/agent_runtime/alembic.ini revision -m "add user assets"`，在生成文件里写 `create_table("user_assets", ...)` 与索引。

- [ ] **Step 4: 运行并确认通过**

Run: `uv run pytest tests/test_agent_assets_service.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add agent-runtime/agent_runtime/assets agent-runtime/agent_runtime/alembic/env.py agent-runtime/agent_runtime/alembic/versions tests/test_agent_assets_service.py
git commit -m "feat(assets): add user asset storage and quota"
```

---

### Task 3: 资产 API（上传/删除/签名/读取）

**Files:**
- Create: `agent-runtime/agent_runtime/assets/api.py`
- Modify: `agent-runtime/agent_runtime/assets/service.py`（工作区引用校验）
- Modify: `agent-runtime/agent_runtime/app.py`（include router）
- Test: `tests/test_agent_assets_api.py`

**Interfaces:**
- Consumes: Task 1/2；`require_owned_workspace`（`agent_runtime.workspaces.service`）；`Workspace`（`agent_runtime.framework.workspace`）；`workspace_files.resolve_relative`。
- Produces:
  - `build_assets_router(get_current_user) -> APIRouter`（由 `app.py` 传入鉴权依赖，避免循环 import）。
  - `POST /api/assets`（Bearer，multipart `file`）→ `{id, mime, size, created_at}`。
  - `DELETE /api/assets/{asset_id}`（Bearer）→ `{deleted: true}`。
  - `POST /api/assets/sign`（Bearer）body `{workspace_id?: str, refs: [str]}` → `{items: [{ref, url, expires_at} | {ref, error}]}`。
  - `GET /api/assets/{token}`（无 Bearer）→ 图片字节，`Content-Type` 正确。
  - service 新增：`async def resolve_workspace_ref(session, *, user_id, workspace_id, path, settings) -> tuple[Path, str]`，返回 `(path, mime)`；失败抛 `AssetError`。

- [ ] **Step 1: 写失败测试**

```python
# tests/test_agent_assets_api.py
# 使用 conftest 的 client / login / bearer / agent_client
async def test_upload_sign_and_fetch(agent_client, client):
    tokens = await login(client, await register(client, "assetsuser"))
    auth = bearer(tokens)
    r = await agent_client.post(
        "/api/assets", headers=auth, files={"file": ("a.png", PNG, "image/png")}
    )
    assert r.status_code == 200
    asset_id = r.json()["id"]
    r = await agent_client.post(
        "/api/assets/sign", headers=auth, json={"refs": [f"asset://{asset_id}"]}
    )
    url = r.json()["items"][0]["url"]
    r = await agent_client.get(url)
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"
    assert r.headers["x-content-type-options"] == "nosniff"


async def test_workspace_ref_and_traversal(agent_client, client):
    tokens = await login(client, await register(client, "wsuser"))
    auth = bearer(tokens)
    ws = (await agent_client.post("/api/workspaces", headers=auth, json={"name": "w"})).json()
    await agent_client.post(
        f"/api/workspaces/{ws['id']}/files?path=",
        headers=auth,
        files={"files": ("a.png", PNG, "image/png")},
    )
    ok = (
        await agent_client.post(
            "/api/assets/sign",
            headers=auth,
            json={"workspace_id": ws["id"], "refs": ["workspace:/a.png"]},
        )
    ).json()
    assert "url" in ok["items"][0]
    bad = (
        await agent_client.post(
            "/api/assets/sign",
            headers=auth,
            json={"workspace_id": ws["id"], "refs": ["workspace:/../a.png"]},
        )
    ).json()
    assert "error" in bad["items"][0]


async def test_cannot_sign_another_users_asset(agent_client, client):
    a = await login(client, await register(client, "asset_a"))
    b = await login(client, await register(client, "asset_b"))
    asset_id = (
        await agent_client.post(
            "/api/assets", headers=bearer(a), files={"file": ("a.png", PNG, "image/png")}
        )
    ).json()["id"]
    r = await agent_client.post(
        "/api/assets/sign", headers=bearer(b), json={"refs": [f"asset://{asset_id}"]}
    )
    assert "error" in r.json()["items"][0]
```

- [ ] **Step 2: 运行并确认失败**

Run: `uv run pytest tests/test_agent_assets_api.py -v`
Expected: FAIL（404/路由不存在）

- [ ] **Step 3: 实现路由与工作区校验**

- Router 用 `build_assets_router(get_current_user)` 构造，不挂全局鉴权；上传/删除/签名用传入的依赖，读取不加。
- `resolve_workspace_ref`：`require_owned_workspace`；`Workspace(settings.workspace_root, user_id, workspace_id, settings).resolve(path)`；拒绝目录/非普通文件/符号链接；`stat().st_size <= settings.image_max_bytes`；读前 16 字节 `sniff_image_mime`。
- 签名 payload：`{"v": 1, "kind": "workspace", "uid": user_id, "wid": workspace_id, "path": rel, "exp": now + ttl}`；asset 为 `{"v": 1, "kind": "asset", "uid": user_id, "aid": asset_id, "exp": ...}`。
- 读取时重新校验归属；workspace 仍走 `resolve_workspace_ref`；asset 查库。
- 响应头：`Content-Disposition: inline`、`X-Content-Type-Options: nosniff`、`Cache-Control: private, max-age=300`。
- 在 `app.py` include：`app.include_router(build_assets_router(get_current_user))`（不要加全局 `dependencies`，否则 GET 也被鉴权）。

- [ ] **Step 4: 运行并确认通过**

Run: `uv run pytest tests/test_agent_assets_api.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add agent-runtime/agent_runtime/assets agent-runtime/agent_runtime/app.py tests/test_agent_assets_api.py
git commit -m "feat(assets): add upload, sign and signed image API"
```

---

### Task 4: Hub Server 简历照片字段与内部路由

**Files:**
- Modify: `hub-server/hub_server/models.py`
- Create: `hub-server/hub_server/internal.py`
- Modify: `hub-server/hub_server/app.py`
- Create: `hub-server/hub_server/alembic/versions/<generated>_add_resume_photo_asset.py`
- Test: `tests/test_hub_resume_photo.py`

**Interfaces:**
- Produces:
  - `Resume.photo_asset_id: Mapped[str | None]`；`as_dict()` 返回 `photo_asset_id`。
  - `PATCH /internal/resumes/{resume_id}/photo`（Bearer）body `{"asset_id": str}`；空字符串清空；只允许自己的简历（管理员规则沿用 `get_resume` 的 owner/admin 语义）；返回更新后的 `as_dict()`。

- [ ] **Step 1: 写失败测试**

```python
# tests/test_hub_resume_photo.py
from hub_server.auth import CurrentUser, reset_current_user, set_current_user
from hub_server.extensions import reset_session_factory, set_session_factory
from hub_server.models import Resume
from hub_server.resumes import save_resume


async def test_set_clear_and_save_preserves_photo(app, client):
    tokens = await login(client, await register(client, "resumeuser"))
    user_id = (await client.get("/api/auth/me", headers=bearer(tokens))).json()["id"]
    async with app.state.sessionmaker() as session:
        row = Resume(user_id=user_id, title="t", content="c")
        session.add(row)
        await session.commit()
        resume_id = row.id
    r = await client.patch(
        f"/internal/resumes/{resume_id}/photo", headers=bearer(tokens), json={"asset_id": "a-1"}
    )
    assert r.status_code == 200 and r.json()["photo_asset_id"] == "a-1"
    # save_resume 只更新 content，不应清空照片（checkpoint 恢复走同一条路径）
    utoken = set_current_user(CurrentUser(id=user_id, username="u", role="user"))
    ftoken = set_session_factory(app.state.sessionmaker)
    try:
        await save_resume("t", "new content")
    finally:
        reset_session_factory(ftoken)
        reset_current_user(utoken)
    async with app.state.sessionmaker() as session:
        assert (await session.get(Resume, resume_id)).photo_asset_id == "a-1"
    r = await client.patch(
        f"/internal/resumes/{resume_id}/photo", headers=bearer(tokens), json={"asset_id": ""}
    )
    assert r.json()["photo_asset_id"] is None
```

- [ ] **Step 2: 运行并确认失败**

Run: `uv run pytest tests/test_hub_resume_photo.py -v`
Expected: FAIL（404/列不存在）

- [ ] **Step 3: 实现**

- 模型加列；`as_dict` 加字段。
- `internal.py` 用 `APIRouter(prefix="/internal", tags=["internal"])`，`@router.patch("/resumes/{resume_id}/photo")`，`Depends(get_current_user)` + `Depends(get_session)`；`asset_id` 为空时置 `None`。
- `app.py` `app.include_router(internal_router)`（不暴露到 gateway，前缀不是 `/api`）。
- 生成迁移：`uv run alembic -c hub-server/hub_server/alembic.ini revision -m "add resume photo asset"`，加 `add_column("resumes", Column("photo_asset_id", Text(), nullable=True))`。

- [ ] **Step 4: 运行并确认通过**

Run: `uv run pytest tests/test_hub_resume_photo.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add hub-server/hub_server/models.py hub-server/hub_server/internal.py hub-server/hub_server/app.py hub-server/hub_server/alembic/versions tests/test_hub_resume_photo.py
git commit -m "feat(resume): store resume photo asset id"
```

---

### Task 5: Agent Runtime 简历照片转发

**Files:**
- Modify: `agent-runtime/agent_runtime/app.py`
- Test: `tests/test_agent_resume_photo_endpoint.py`

**Interfaces:**
- Consumes: `get_asset`（Task 2）、`POST /api/assets`（Task 3）、hub-server `PATCH /internal/resumes/{id}/photo`（Task 4）。
- Produces:
  - `POST /api/resume/{resume_id}/photo`（Bearer）body `{"asset_id": str}`。
  - 先校验 `get_asset(session, asset_id, user_id=user["id"])` 存在；否则 404。
  - 用 `request.app.state.http_client` 带 Bearer 调 `f"{request.app.config['HUB_SERVER_URL']}/internal/resumes/{resume_id}/photo"`；hub 返回 404 → 404，其他非 2xx → 502；成功返回 hub 的 JSON。

- [ ] **Step 1: 写失败测试**

用 `httpx.MockTransport` 替换 `agent_app.state.http_client`，断言：
- 上传 asset 后调用端点，转发请求的 path/body/token 正确；
- 不存在的 asset → 404 且不发请求；
- hub 返回 404 → 404。

- [ ] **Step 2: 运行并确认失败**

Run: `uv run pytest tests/test_agent_resume_photo_endpoint.py -v`
Expected: FAIL（路由不存在）

- [ ] **Step 3: 实现端点与转发**

- 路由放在现有 resume 路由附近；body 用 Pydantic `AssetIdBody`。
- 用 `httpx.AsyncClient` 的 `patch(..., headers={"Authorization": f"Bearer {token}"}, json={"asset_id": ...})`。
- 错误映射参考现有 `_forward` 的风格。

- [ ] **Step 4: 运行并确认通过**

Run: `uv run pytest tests/test_agent_resume_photo_endpoint.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add agent-runtime/agent_runtime/app.py tests/test_agent_resume_photo_endpoint.py
git commit -m "feat(resume): forward resume photo updates to hub-server"
```

---

### Task 6: 前端纯函数与 Node 测试

**Files:**
- Create: `web-console/src/trustedImages.js`
- Create: `web-console/src/trustedImages.test.js`
- Modify: `web-console/package.json`

**Interfaces:**
- Produces:
  - `extractImageRefs(text: string) -> string[]`（唯一化，保留出现顺序）。
  - `isTrustedImageSrc(src: string) -> boolean`（`^/api/assets/[A-Za-z0-9._-]+$`）。
  - `rewriteImageRefs(text: string, urlByRef: Record<string,string>) -> string`：有 URL 替换 `src`；没有则把整个图片语法替换为 alt 文本（alt 为空时 `图片不可用`）。
  - `findSavedResume(events: Array) -> {id: string, title?: string} | null`：从 `kind="tool_result"`、`tool_name="save_resume"`、`ok=true`、`meta.data.id` 取最后一条。

- [ ] **Step 1: 写失败测试**

```javascript
// web-console/src/trustedImages.test.js
import test from "node:test";
import assert from "node:assert/strict";
import { extractImageRefs, isTrustedImageSrc, rewriteImageRefs, findSavedResume } from "./trustedImages.js";

test("extractImageRefs keeps workspace and asset refs", () => {
  const text = "a ![x](workspace:/a.png) b ![y](asset://abc) c ![z](https://e/x.png)";
  assert.deepEqual(extractImageRefs(text), ["workspace:/a.png", "asset://abc"]);
});

test("rewriteImageRefs replaces trusted urls and degrades missing ones", () => {
  assert.equal(
    rewriteImageRefs("![x](workspace:/a.png) ![y](asset://abc)", {
      "workspace:/a.png": "/api/assets/t1",
    }),
    "![x](/api/assets/t1) y"
  );
});

test("isTrustedImageSrc only allows signed asset paths", () => {
  assert.equal(isTrustedImageSrc("/api/assets/abc"), true);
  assert.equal(isTrustedImageSrc("https://evil/x.png"), false);
  assert.equal(isTrustedImageSrc("data:image/png;base64,xx"), false);
});

test("findSavedResume returns latest save_resume id", () => {
  const events = [
    { kind: "tool_result", tool_name: "save_resume", ok: true, meta: { data: { id: 1 } } },
    { kind: "tool_result", tool_name: "save_resume", ok: true, meta: { data: { id: 2, title: "B" } } },
  ];
  assert.deepEqual(findSavedResume(events), { id: "2", title: "B" });
});
```

- [ ] **Step 2: 运行并确认失败**

Run: `cd web-console && node --test src/trustedImages.test.js`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现纯函数与 npm 脚本**

- 在 `package.json` 的 `scripts` 加 `"test": "node --test src/trustedImages.test.js"`。
- 正则只匹配 `workspace:` 和 `asset://`，`workspace:` 的路径不含空白/右括号。
- `rewriteImageRefs` 按匹配位置替换，保留其余文本。

- [ ] **Step 4: 运行并确认通过**

Run: `cd web-console && npm test`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add web-console/src/trustedImages.js web-console/src/trustedImages.test.js web-console/package.json
git commit -m "feat(web): add trusted image ref helpers"
```

---

### Task 7: 前端资产 API、MarkdownView 与 DOMPurify

**Files:**
- Create: `web-console/src/api/assets.js`
- Create: `web-console/src/components/MarkdownView.vue`
- Modify: `web-console/src/markdown.js`
- Modify: `web-console/src/api/agent.js`

**Interfaces:**
- Consumes: `request`/`requestForm`（`web-console/src/api.js`）、Task 6 纯函数。
- Produces:
  - `uploadAsset(file) -> Promise<{id, mime, size}>`
  - `deleteAsset(id) -> Promise`
  - `signAssetRefs(workspaceId, refs) -> Promise<{items: Array}>`
  - `setResumePhoto(resumeId, assetId) -> Promise`
  - `MarkdownView` props：`text: string`、`workspaceId?: string`、`assetsOnly?: boolean`；`assetsOnly` 时不处理 `workspace:` 引用。
  - `renderMarkdown(text)` 仍存在；`FORBID_TAGS` 去掉 `img`，安装 `afterSanitizeAttributes` hook：非 `isTrustedImageSrc(src)` 的 `IMG` 移除；通过的加 `loading=lazy`、`decoding=async`、`referrerpolicy=no-referrer`。

- [ ] **Step 1: 写失败测试/验证点**

- 在 `trustedImages.test.js` 增加 `isTrustedImageSrc("/api/assets/a.b-c") === true`、`isTrustedImageSrc("/api/assets/../x") === false`。
- `npm run build` 当前通过；Task 结束后仍需通过。

- [ ] **Step 2: 实现 API 与 MarkdownView**

- `assets.js` 用 `requestForm("/api/assets", { files: ... })`；签名用 `request("/api/assets/sign", {method:"POST", body:{workspace_id, refs}})`。
- `MarkdownView.vue`：
  - `onMounted`/`watch`：提取 refs → 调 `signAssetRefs` → `rewriteImageRefs` → `renderMarkdown` → `html.value`。
  - `assetsOnly` 为 true 时只保留 `asset://`（过滤 workspace refs）。
  - 签名失败：把该项从 `urlByRef` 去掉，降级 alt；不抛到界面。
  - 内存缓存：模块级 `Map`，key `${workspaceId}|${ref}`，过期前 30 秒复用。
- `markdown.js` hook 只放行 `isTrustedImageSrc`；`img` 从 `FORBID_TAGS` 移除，其余保持。

- [ ] **Step 3: 运行构建**

Run: `cd web-console && npm test && npm run build`
Expected: 测试 PASS，构建成功。

- [ ] **Step 4: 提交**

```bash
git add web-console/src/api/assets.js web-console/src/components/MarkdownView.vue web-console/src/markdown.js web-console/src/api/agent.js web-console/src/trustedImages.test.js
git commit -m "feat(web): render trusted images through signed urls"
```

---

### Task 8: 聊天渲染接入

**Files:**
- Modify: `web-console/src/components/MessageBubble.vue`
- Modify: `web-console/src/components/AgentChat.vue`
- Modify: `web-console/src/views/ResumeView.vue`（MessageBubble 的 workspace 参数）

**Interfaces:**
- `MessageBubble` 新 prop：`workspaceId?: string`；assistant 内容改用 `MarkdownView`，user 保持纯文本。
- `AgentChat` 在 `<MessageBubble>` 上传 `:workspace-id="workspaceStore.selectedWorkspaceId"`（打开会话时 `useWorkspaceShell` 会把该会话所属工作区设为选中）。
- `ResumeView` 同样传 `workspaceStore.selectedWorkspaceId`。

- [ ] **Step 1: 实现接入**

- 替换 `MessageBubble` 里的 `renderMarkdown`/`v-html` 为 `<MarkdownView :text="content" :workspace-id="workspaceId" />`。
- 确认 user 气泡仍是 `{{ content }}`。

- [ ] **Step 2: 构建与浏览器验证**

Run: `cd web-console && npm run build`
Expected: 成功。
浏览器验证：聊天里 `![x](workspace:/a.png)`（先上传/生成图）显示；外部 URL 不显示、保留 alt。

- [ ] **Step 3: 提交**

```bash
git add web-console/src/components/MessageBubble.vue web-console/src/components/AgentChat.vue web-console/src/views/ResumeView.vue
git commit -m "feat(web): render trusted workspace images in chat"
```

---

### Task 9: 简历预览与照片关联

**Files:**
- Modify: `web-console/src/components/ResumePreview.vue`
- Modify: `web-console/src/views/ResumeView.vue`
- Modify: `web-console/src/composables/useConversation.js`
- Modify: `web-console/src/api/agent.js`

**Interfaces:**
- `ResumePreview` props：`markdown: string`、`photoAssetId?: string`；Markdown 用 `MarkdownView :assets-only="true"`；照片用签名 URL 单独渲染。
- `useConversation({ ..., onRunCompleted })`：在 `applyRunResult` 返回 `completed` 后调用 `onRunCompleted({ sessionId, runId })`（发送和审批两条路径都调用）。
- `ResumeView`：
  - 状态 `currentResumeId`、`pendingPhotoAssetId`、`lastEventId`、`photoBusy`、`photoError`。
  - 上传照片：`uploadAsset` → 若 `currentResumeId` 已知则 `setResumePhoto`；否则暂存并显示本地签名预览。
  - `onRunCompleted`：`getAgentEvents("resume", sid, {after_id: lastEventId})` → `findSavedResume` → 更新 `currentResumeId` / `lastEventId` → 若有 pending 则 `setResumePhoto`。
  - `openResumeItem`：把 `detail.photo_asset_id` 放进 `openResume`，并设置 `currentResumeId = detail.id`。
  - `startNew` 后清空 pending/current/lastEventId。

- [ ] **Step 1: 实现**

- `useConversation` 保存 `onRunCompleted` 参数；`sendUserMessage` 和 `sendApprovalDecision` 在 `applyRunResult` 返回 `"completed"` 后 `await onRunCompleted?.({ sessionId: sessionId.value, runId: data.run_id || "" })`（带代次检查，回调内部自己吞掉错误）。
- `api/agent.js` 加 `setResumePhoto(resumeId, assetId)` → `POST /api/resume/{id}/photo`；事件拉取用现有 `getAgentEvents(agent, sessionId, { afterId })`。
- `ResumeView` 模板加照片上传按钮/预览；图片文件选择 `accept="image/png,image/jpeg,image/webp,image/gif"`。
- `onRunCompleted` 里：`const events = await getAgentEvents("resume", sid, { afterId: lastEventId }); const saved = findSavedResume(events);` 更新 `lastEventId` 到本次事件的最大 `id`，再按 `saved` 写 `currentResumeId` / 应用 pending。
- 签名照片 URL：复用 `signAssetRefs(null, [asset://id])` 或 MarkdownView 的缓存；照片单独请求一个签名 URL。

- [ ] **Step 2: 测试与构建**

Run: `cd web-console && npm test && npm run build`
Expected: PASS/成功。

- [ ] **Step 3: 浏览器验证**

打开已保存简历 → 上传照片 → 预览显示；新草稿上传照片 → agent 保存 → 照片自动出现；清空 → 不显示。

- [ ] **Step 4: 提交**

```bash
git add web-console/src/components/ResumePreview.vue web-console/src/views/ResumeView.vue web-console/src/composables/useConversation.js web-console/src/api/agent.js
git commit -m "feat(web): attach photos to resumes after save"
```

---

### Task 10: Prompt、Pillow、Referrer-Policy 与 README

**Files:**
- Modify: `agent-runtime/agent_runtime/framework/presets/chat.py`
- Modify: `agent-runtime/agent_runtime/framework/presets/general.py`
- Modify: `agent-runtime/agent_runtime/framework/presets/resume.py`
- Modify: `sandbox/pyproject.toml`
- Modify: `sandbox/requirements.txt`
- Modify: `gateway/nginx/default.conf.template`
- Modify: `deploy/docker-compose.yml`（agent-runtime 环境变量：`AGENT_ASSET_SIGNING_KEY`、`AGENT_ASSET_URL_TTL`、`AGENT_IMAGE_MAX_BYTES`、`AGENT_ASSET_MAX_COUNT`、`AGENT_ASSET_MAX_BYTES`）
- Modify: `deploy/.env.example`（同名变量与说明）
- Modify: `README.md`
- Test: `tests/test_agent_prompts_images.py`

**Interfaces:**
- chat/general prompt 增加：工作区图片用 `![说明](workspace:/相对路径)`，禁止外部 URL/data URI/HTML img。
- resume prompt 增加：作品图用 `asset://<id>`，不要编造 id。
- sandbox 依赖加 `pillow`；`scripts/requirements.sh` 重新生成 `sandbox/requirements.txt`。
- nginx `server` 块加 `add_header Referrer-Policy no-referrer always;`，并在带 `add_header` 的 `location /assets/`、`location = /index.html` 内重复（nginx add_header 不继承）。

- [ ] **Step 1: 写失败测试**

```python
# tests/test_agent_prompts_images.py
from agent_runtime.framework.presets.chat import CHAT_AGENT
from agent_runtime.framework.presets.general import GENERAL_AGENT
from agent_runtime.framework.presets.resume import RESUME_AGENT


def test_workspace_image_instruction_in_chat_and_general():
    assert "workspace:/" in CHAT_AGENT.system_prompt
    assert "workspace:/" in GENERAL_AGENT.system_prompt


def test_resume_asset_instruction():
    assert "asset://" in RESUME_AGENT.system_prompt
```

- [ ] **Step 2: 运行并确认失败**

Run: `uv run pytest tests/test_agent_prompts_images.py -v`
Expected: FAIL

- [ ] **Step 3: 实现与重新生成依赖**

- 更新三处 prompt 字符串。
- `sandbox/pyproject.toml` dependencies 加 `"pillow>=13.0.0"`；运行 `uv lock` 和 `bash scripts/requirements.sh`（若脚本需要参数，按脚本注释执行），确认 `sandbox/requirements.txt` 出现 pillow。
- `deploy/docker-compose.yml` 的 `agent-runtime` environment 加五个 `AGENT_ASSET_*` / `AGENT_IMAGE_MAX_BYTES` 变量（带 `${...:-默认值}`），`deploy/.env.example` 加对应注释。
- nginx 加 header。
- README 把“图片会被移除”改为“图片只支持受控引用（workspace:/asset:），外部 URL 仍会被移除；简历照片通过工作台上传”。

- [ ] **Step 4: 验证**

Run: `uv run pytest tests/test_agent_prompts_images.py -v`
Expected: PASS
Run: `docker compose -f deploy/docker-compose.yml build sandbox && docker run --rm --entrypoint python agent-hub-sandbox:local -c "import PIL; print(PIL.__version__)"`
Expected: 打印 Pillow 版本。

- [ ] **Step 5: 提交**

```bash
git add agent-runtime/agent_runtime/framework/presets sandbox/pyproject.toml sandbox/requirements.txt gateway/nginx/default.conf.template deploy/docker-compose.yml deploy/.env.example README.md tests/test_agent_prompts_images.py uv.lock
git commit -m "feat: document and enable trusted images"
```

---

### Task 11: 端到端验证

**Files:**
- No new files.

- [ ] **Step 1: 全量后端测试**

Run: `uv run pytest -q`
Expected: 全部通过。

- [ ] **Step 2: 前端测试与构建**

Run: `cd web-console && npm test && npm run build`
Expected: 全部通过。

- [ ] **Step 3: 迁移与本地栈**

Run:
```bash
cd deploy
docker compose -f docker-compose.yml -f docker-compose.browser.yml -f docker-compose.embedding.cpu.yml up -d --build db migrate-hub-server migrate-agent-runtime agent-runtime hub-server gateway sandbox tool-bridge kb-worker
```
Expected: 服务 healthy；两个迁移服务 exit 0。

- [ ] **Step 4: 浏览器端到端**

- 开启 `AGENT_WORKSPACE_TOOLS_ENABLED=true` 并重建 agent-runtime；让 agent 用 Pillow 生成 PNG，回复 `workspace:/...`，聊天显示图片。
- 打开已保存简历 → 上传照片 → 预览显示；新草稿上传照片 → 保存后自动显示；清空后消失。
- 外部图片 URL、`data:`、`<style>`、表单仍不渲染。

- [ ] **Step 5: 确认工作区状态**

Run: `git status --short`
Expected: 只包含本计划任务的改动；不要把 Ollama 相关的未跟踪文件（`deploy/ollama/`、`deploy/docker-compose.embedding.cpu.yml`、`.gitignore` 改动）纳入提交。本任务无新文件，不单独提交。

---

## Self-Review

- **Spec coverage:** 签名/读取（Task 1/3）、用户资产（Task 2）、工作区图片（Task 3）、简历照片（Task 4/5/9）、前端渲染（Task 6/7/8）、prompt（Task 10）、Pillow（Task 10）、Referrer-Policy/README（Task 10）、E2E（Task 11）。
- **Review Focus 覆盖:** 篡改/过期/越权在 Task 1/3；路径越界在 Task 3；MIME/HTML 伪装在 Task 1/2/3；XSS 在 Task 6/7；照片保留在 Task 4/5/9。
- **类型一致:** `asset_id`/`photo_asset_id`/`workspace_id`/`ref` 命名在任务间一致；`findSavedResume` 返回 `{id, title}`，供 Task 9 使用。
- **已知边界:** SVG、外部图片代理（B）、结构化简历（C）不在本计划内。
