import pytest
from agent_runtime.assets.service import (
    AssetError,
    AssetQuotaExceeded,
    AssetTooLarge,
    create_asset,
    delete_asset,
    get_asset,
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
