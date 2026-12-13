"""知识库异步入库任务：API、状态机、worker 领取/处理/取消/stale。"""

from __future__ import annotations

import datetime as dt
from dataclasses import replace

import pytest
from agent_runtime.framework.config import Settings
from agent_runtime.kb_worker import process_claimed_job
from agent_runtime.knowledge.embeddings import EmbeddingUnavailable
from agent_runtime.knowledge.jobs import claim_job, recover_stale_jobs
from agent_runtime.knowledge.models import KbJob

from tests.conftest import login, register
from tests.fakes import FakeEmbeddingProvider


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def admin_token(client):
    await register(client, "jobadmin")
    return (await login(client, "jobadmin"))["access_token"]


@pytest.fixture
async def token(client, admin_token):
    await register(client, "jobuser")
    return (await login(client, "jobuser"))["access_token"]


@pytest.fixture
async def token_b(client, admin_token, token):
    await register(client, "jobother")
    return (await login(client, "jobother"))["access_token"]


@pytest.fixture
def fake_embedding(agent_app):
    provider = FakeEmbeddingProvider()
    agent_app.config["EMBEDDING_PROVIDER"] = provider
    return provider


class FailingProvider:
    dim = 1024

    def embed(self, texts):
        raise EmbeddingUnavailable("embedding 服务不可用")


async def create_kb(agent_client, token: str, name: str = "任务测试", visibility: str = "private"):
    response = await agent_client.post(
        "/api/knowledge/bases",
        json={"name": name, "description": "任务测试", "visibility": visibility},
        headers=auth(token),
    )
    assert response.status_code == 201, response.text
    return response.json()


async def upload_jobs(agent_client, token: str, kb_id: str, files: list[tuple[str, bytes]]):
    payload = [("files", (filename, content)) for filename, content in files]
    return await agent_client.post(
        f"/api/knowledge/bases/{kb_id}/documents/jobs",
        files=payload,
        headers=auth(token),
    )


async def process_next(agent_app) -> None:
    async with agent_app.state.sessionmaker() as session:
        job = await claim_job(session)
        assert job is not None
        await process_claimed_job(agent_app, session, job, agent_app.config["AGENT_SETTINGS"])


async def job_payload(agent_client, token: str, job_id: str) -> dict:
    response = await agent_client.get(f"/api/knowledge/jobs/{job_id}", headers=auth(token))
    assert response.status_code == 200, response.text
    return response.json()


async def test_async_upload_and_worker_ready(agent_client, agent_app, token, fake_embedding):
    kb = await create_kb(agent_client, token)
    response = await upload_jobs(
        agent_client,
        token,
        kb["id"],
        [
            ("a.md", "# 政策\n\n退款 15 天".encode()),
            ("b.txt", "纯文本内容".encode()),
        ],
    )
    assert response.status_code == 202, response.text
    jobs = response.json()["jobs"]
    assert len(jobs) == 2
    assert all(job["status"] == "queued" for job in jobs)

    await process_next(agent_app)
    ready = [await job_payload(agent_client, token, job["id"]) for job in jobs]
    assert any(job["status"] == "ready" for job in ready)

    async with agent_app.state.sessionmaker() as session:
        remaining = await claim_job(session)
        assert remaining is not None
        await process_claimed_job(agent_app, session, remaining, agent_app.config["AGENT_SETTINGS"])
    ready = [await job_payload(agent_client, token, job["id"]) for job in jobs]
    assert all(job["status"] == "ready" for job in ready)
    assert all(job["attempts"] == 1 for job in ready)
    assert all(job["chunk_count"] > 0 for job in ready)


async def test_batch_validation_all_or_nothing(agent_client, agent_app, token):
    kb = await create_kb(agent_client, token)
    response = await upload_jobs(
        agent_client,
        token,
        kb["id"],
        [("ok.md", b"# ok"), ("bad.png", b"fake")],
    )
    assert response.status_code == 400
    listing = (await agent_client.get("/api/knowledge/jobs", headers=auth(token))).json()
    assert listing["total"] == 0

    agent_app.config["AGENT_SETTINGS"] = replace(Settings(), kb_batch_max_files=1)
    response = await upload_jobs(
        agent_client, token, kb["id"], [("a.md", b"# a\n\nbody"), ("b.md", b"# b\n\nbody")]
    )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "batch_too_many"

    agent_app.config["AGENT_SETTINGS"] = replace(Settings(), kb_batch_max_bytes=10)
    response = await upload_jobs(agent_client, token, kb["id"], [("a.md", b"x" * 20)])
    assert response.status_code == 413


async def test_duplicate_checksum_is_skipped(agent_client, token, fake_embedding):
    kb = await create_kb(agent_client, token)
    payload = b"# duplicate\n\nsame content"
    first = await upload_jobs(agent_client, token, kb["id"], [("a.md", payload)])
    assert first.status_code == 202
    second = await upload_jobs(agent_client, token, kb["id"], [("b.md", payload)])
    assert second.status_code == 202
    body = second.json()
    assert body["jobs"] == []
    assert body["skipped"][0]["reason"] == "exists"
    listing = (await agent_client.get("/api/knowledge/jobs", headers=auth(token))).json()
    assert listing["total"] == 1


async def test_list_pagination_filters_and_permissions(
    agent_client, admin_token, token, token_b, fake_embedding
):
    kb = await create_kb(agent_client, token)
    for index in range(3):
        response = await upload_jobs(
            agent_client,
            token,
            kb["id"],
            [(f"policy-{index}.md", f"# 政策 {index}".encode())],
        )
        assert response.status_code == 202

    page = (
        await agent_client.get("/api/knowledge/jobs?limit=2&offset=0", headers=auth(token))
    ).json()
    assert len(page["items"]) == 2
    assert page["total"] == 3
    offset = (
        await agent_client.get("/api/knowledge/jobs?limit=2&offset=2", headers=auth(token))
    ).json()
    assert len(offset["items"]) == 1

    filtered = (
        await agent_client.get("/api/knowledge/jobs?status=queued&q=policy-1", headers=auth(token))
    ).json()
    assert filtered["total"] == 1
    assert filtered["items"][0]["filename"] == "policy-1.md"

    assert (await agent_client.get("/api/knowledge/jobs", headers=auth(token_b))).json()[
        "total"
    ] == 0
    assert (await agent_client.get("/api/knowledge/jobs", headers=auth(admin_token))).json()[
        "total"
    ] == 3


async def test_retry_failed_job(agent_client, agent_app, token, fake_embedding):
    kb = await create_kb(agent_client, token)
    job = (
        await upload_jobs(agent_client, token, kb["id"], [("a.md", b"# retry me\n\nbody")])
    ).json()["jobs"][0]

    agent_app.config["EMBEDDING_PROVIDER"] = FailingProvider()
    await process_next(agent_app)
    failed = await job_payload(agent_client, token, job["id"])
    assert failed["status"] == "failed"
    assert failed["error"]

    retried = await agent_client.post(f"/api/knowledge/jobs/{job['id']}/retry", headers=auth(token))
    assert retried.status_code == 200
    assert retried.json()["status"] == "queued"

    agent_app.config["EMBEDDING_PROVIDER"] = fake_embedding
    await process_next(agent_app)
    ready = await job_payload(agent_client, token, job["id"])
    assert ready["status"] == "ready", ready
    assert ready["attempts"] == 2
    assert ready["chunk_count"] > 0


async def test_cancel_queued_and_running(agent_client, agent_app, token, fake_embedding):
    kb = await create_kb(agent_client, token)
    queued = (
        await upload_jobs(agent_client, token, kb["id"], [("queued.md", b"# queued\n\nbody")])
    ).json()["jobs"][0]
    response = await agent_client.post(
        f"/api/knowledge/jobs/{queued['id']}/cancel", headers=auth(token)
    )
    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"

    running = (
        await upload_jobs(agent_client, token, kb["id"], [("running.md", b"# running\n\nbody")])
    ).json()["jobs"][0]
    async with agent_app.state.sessionmaker() as session:
        job = await claim_job(session)
        assert job is not None
        assert job.id == running["id"]
        running_id = job.id
    response = await agent_client.post(
        f"/api/knowledge/jobs/{running['id']}/cancel", headers=auth(token)
    )
    assert response.status_code == 200
    assert response.json()["cancel_requested"] is True
    async with agent_app.state.sessionmaker() as session:
        job = await session.get(KbJob, running_id)
        await process_claimed_job(agent_app, session, job, agent_app.config["AGENT_SETTINGS"])
    cancelled = await job_payload(agent_client, token, running["id"])
    assert cancelled["status"] == "cancelled", cancelled
    assert cancelled["chunk_count"] == 0


async def test_stale_running_job_is_failed(agent_client, agent_app, token, fake_embedding):
    kb = await create_kb(agent_client, token)
    job_data = (
        await upload_jobs(agent_client, token, kb["id"], [("stale.md", b"# stale\n\nbody")])
    ).json()["jobs"][0]
    async with agent_app.state.sessionmaker() as session:
        job = await claim_job(session)
        assert job is not None
        job.started_at = dt.datetime.now(dt.UTC) - dt.timedelta(hours=2)
        await session.commit()
        recovered = await recover_stale_jobs(session, replace(Settings(), kb_job_stale_seconds=1))
        assert recovered == 1
    stale = await job_payload(agent_client, token, job_data["id"])
    assert stale["status"] == "failed"
    assert "超时" in stale["error"]


async def test_invalid_state_transitions(agent_client, agent_app, token, fake_embedding):
    kb = await create_kb(agent_client, token)
    job = (
        await upload_jobs(agent_client, token, kb["id"], [("ready.md", b"# ready\n\nbody")])
    ).json()["jobs"][0]
    await process_next(agent_app)
    payload = await job_payload(agent_client, token, job["id"])
    assert payload["status"] == "ready", payload.get("error")
    retry = await agent_client.post(f"/api/knowledge/jobs/{job['id']}/retry", headers=auth(token))
    cancel = await agent_client.post(f"/api/knowledge/jobs/{job['id']}/cancel", headers=auth(token))
    assert retry.status_code == 409
    assert cancel.status_code == 409


async def test_shared_job_permissions(agent_client, admin_token, token_b, fake_embedding):
    kb = await create_kb(agent_client, admin_token, name="共享任务", visibility="shared")
    job = (
        await upload_jobs(agent_client, admin_token, kb["id"], [("shared.md", b"# shared\n\nbody")])
    ).json()["jobs"][0]
    listing = (await agent_client.get("/api/knowledge/jobs", headers=auth(token_b))).json()
    assert any(item["id"] == job["id"] for item in listing["items"])
    assert (
        await agent_client.post(f"/api/knowledge/jobs/{job['id']}/retry", headers=auth(token_b))
    ).status_code == 403


async def test_worker_without_embedding(agent_client, agent_app, token):
    kb = await create_kb(agent_client, token)
    job = (
        await upload_jobs(agent_client, token, kb["id"], [("no-embed.md", b"# no embed\n\nbody")])
    ).json()["jobs"][0]
    agent_app.config["EMBEDDING_PROVIDER"] = None
    agent_app.config["AGENT_SETTINGS"] = replace(Settings(), embedding_base_url="")
    await process_next(agent_app)
    failed = await job_payload(agent_client, token, job["id"])
    assert failed["status"] == "failed"
    assert "未配置" in failed["error"]


async def test_claim_once_per_job(agent_client, agent_app, token, fake_embedding):
    kb = await create_kb(agent_client, token)
    await upload_jobs(agent_client, token, kb["id"], [("a.md", b"# a\n\nbody")])
    await upload_jobs(agent_client, token, kb["id"], [("b.md", b"# b\n\nbody")])
    async with agent_app.state.sessionmaker() as session:
        first = await claim_job(session)
        second = await claim_job(session)
        third = await claim_job(session)
        assert first is not None and second is not None
        assert first.id != second.id
        assert third is None
