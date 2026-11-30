"""ASGI 测试辅助的最小探针用例。"""

import httpx
from fastapi import FastAPI
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import create_async_engine

from tests.asgi_utils import alembic_upgrade_async, async_client, live_server


def _probe_app() -> FastAPI:
    app = FastAPI()

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


async def test_async_client_against_asgi_app():
    async with async_client(_probe_app()) as client:
        response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_live_server_serves_real_port():
    with live_server(_probe_app()) as base_url:
        async with httpx.AsyncClient() as client:
            response = await client.get(f"{base_url}/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def _probe_alembic_ini(tmp_path) -> str:
    """自包含的最小 Alembic 项目，避免探针依赖任何服务的 env.py。"""
    script = tmp_path / "alembic"
    (script / "versions").mkdir(parents=True)
    (script / "env.py").write_text(
        """
import asyncio

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine

config = context.config
url = config.attributes.get("url") or config.get_main_option("sqlalchemy.url")


def do_run(connection):
    context.configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()


async def run():
    engine = create_async_engine(url)
    async with engine.connect() as connection:
        await connection.run_sync(do_run)
    await engine.dispose()


asyncio.run(run())
""".strip()
    )
    ini = tmp_path / "alembic.ini"
    ini.write_text(f"[alembic]\nscript_location = {script}\n")
    return str(ini)


async def _has_table(url: str, name: str) -> bool:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            return await connection.run_sync(lambda conn: inspect(conn).has_table(name))
    finally:
        await engine.dispose()


async def test_alembic_upgrade_async(empty_database_url, tmp_path):
    await alembic_upgrade_async(empty_database_url, _probe_alembic_ini(tmp_path))

    assert await _has_table(empty_database_url, "alembic_version")
