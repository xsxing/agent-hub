"""图片附件解析与多模态内容块单元测试。"""

import base64

import pytest
from agent_runtime.assets.attachments import (
    ImageAttachmentError,
    resolve_image_attachments,
    resolve_stored_images,
)
from agent_runtime.assets.models import UserAsset
from agent_runtime.assets.service import create_asset
from agent_runtime.assets.signing import sign_asset_token
from agent_runtime.framework.config import Settings
from agent_runtime.framework.multimodal import build_user_content, image_content_part
from sqlalchemy import select

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def _settings(**overrides):
    return Settings(asset_signing_key="sign-key", **overrides)


async def _asset(db, user_id=1, data=PNG, name="a.png"):
    settings = _settings()
    asset = await create_asset(db, user_id=user_id, filename=name, data=data, settings=settings)
    await db.commit()
    return asset


def test_image_content_part_uses_base64_data_url():
    part = image_content_part("image/png", PNG, "high")
    assert part["type"] == "image_url"
    assert part["image_url"]["detail"] == "high"
    prefix = "data:image/png;base64,"
    assert part["image_url"]["url"].startswith(prefix)
    assert base64.b64decode(part["image_url"]["url"][len(prefix) :]) == PNG


def test_build_user_content_keeps_string_without_images():
    assert build_user_content("hello", []) == "hello"
    part = image_content_part("image/png", PNG)
    assert build_user_content("hello", [part]) == [
        {"type": "text", "text": "hello"},
        part,
    ]


async def test_resolve_by_asset_id_and_metadata(agent_db):
    asset = await _asset(agent_db, user_id=7)
    images = await resolve_image_attachments(
        agent_db,
        user_id=7,
        attachments=[{"asset_id": asset.id, "detail": "low"}],
        settings=_settings(),
    )
    assert len(images) == 1
    image = images[0]
    assert image.metadata() == {
        "asset_id": asset.id,
        "mime": "image/png",
        "size": len(PNG),
        "detail": "low",
    }
    assert image.content == PNG
    assert image.content_part()["image_url"]["detail"] == "low"


async def test_resolve_by_signed_token_and_reject_other_user(agent_db):
    asset = await _asset(agent_db, user_id=7)
    token = sign_asset_token({"v": 1, "kind": "asset", "uid": 7, "aid": asset.id}, "sign-key", 60)
    image = (
        await resolve_image_attachments(
            agent_db,
            user_id=7,
            attachments=[{"asset_token": token}],
            settings=_settings(),
        )
    )[0]
    assert image.asset_id == asset.id

    with pytest.raises(ImageAttachmentError) as info:
        await resolve_image_attachments(
            agent_db,
            user_id=8,
            attachments=[{"asset_token": token}],
            settings=_settings(),
        )
    assert info.value.code == "invalid_asset_token"

    with pytest.raises(ImageAttachmentError) as info:
        await resolve_image_attachments(
            agent_db,
            user_id=8,
            attachments=[{"asset_id": asset.id}],
            settings=_settings(),
        )
    assert info.value.code == "asset_not_found"


async def test_resolve_accepts_signed_url_alias(agent_db):
    asset = await _asset(agent_db, user_id=7)
    token = sign_asset_token({"v": 1, "kind": "asset", "uid": 7, "aid": asset.id}, "sign-key", 60)
    from_url = (
        await resolve_image_attachments(
            agent_db,
            user_id=7,
            attachments=[{"url": f"/api/assets/{token}"}],
            settings=_settings(),
        )
    )[0]
    from_asset_ref = (
        await resolve_image_attachments(
            agent_db,
            user_id=7,
            attachments=[{"url": f"asset://{asset.id}"}],
            settings=_settings(),
        )
    )[0]
    assert from_url.asset_id == asset.id
    assert from_asset_ref.asset_id == asset.id

    with pytest.raises(ImageAttachmentError) as info:
        await resolve_image_attachments(
            agent_db,
            user_id=7,
            attachments=[{"url": "https://evil.example/a.png"}],
            settings=_settings(),
        )
    assert info.value.code == "invalid_asset_token"


async def test_resolve_rejects_bad_input_and_count(agent_db):
    asset = await _asset(agent_db, user_id=7)
    settings = _settings(chat_image_max_count=1)
    with pytest.raises(ImageAttachmentError) as info:
        await resolve_image_attachments(
            agent_db,
            user_id=7,
            attachments=[{"asset_id": asset.id}, {"asset_id": asset.id}],
            settings=settings,
        )
    assert info.value.code == "too_many_images"

    with pytest.raises(ImageAttachmentError) as info:
        await resolve_image_attachments(
            agent_db,
            user_id=7,
            attachments=[{"asset_id": asset.id, "asset_token": "x"}],
            settings=_settings(),
        )
    assert info.value.code == "invalid_image_attachment"

    with pytest.raises(ImageAttachmentError) as info:
        await resolve_image_attachments(
            agent_db,
            user_id=7,
            attachments=[{"asset_token": "bad.token"}],
            settings=_settings(),
        )
    assert info.value.code == "invalid_asset_token"


async def test_resolve_rejects_oversize_and_non_image(agent_db):
    settings = _settings(image_max_bytes=4)
    asset = await _asset(agent_db, user_id=7)
    with pytest.raises(ImageAttachmentError) as info:
        await resolve_image_attachments(
            agent_db,
            user_id=7,
            attachments=[{"asset_id": asset.id}],
            settings=settings,
        )
    assert info.value.code == "image_too_large"

    # 旧数据/异常写入的非图片内容也必须拒绝
    bad = UserAsset(
        id="bad-asset",
        user_id=7,
        filename="x.png",
        mime="image/png",
        size=5,
        content=b"hello",
    )
    agent_db.add(bad)
    await agent_db.commit()
    with pytest.raises(ImageAttachmentError) as info:
        await resolve_image_attachments(
            agent_db,
            user_id=7,
            attachments=[{"asset_id": bad.id}],
            settings=_settings(),
        )
    assert info.value.code == "unsupported_image"


async def test_resolve_stored_images_skips_deleted(agent_db):
    asset = await _asset(agent_db, user_id=7)
    metadata = [{"asset_id": asset.id, "mime": "image/png", "size": len(PNG), "detail": "auto"}]
    images = await resolve_stored_images(
        agent_db, user_id=7, metadata=metadata, settings=_settings()
    )
    assert [image.asset_id for image in images] == [asset.id]
    assert (
        await resolve_stored_images(
            agent_db,
            user_id=7,
            metadata=[{"asset_id": "missing", "detail": "auto"}],
            settings=_settings(),
        )
        == []
    )
    assert (await agent_db.scalars(select(UserAsset))).all()
