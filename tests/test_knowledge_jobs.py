"""知识库异步入库任务：API、状态机、worker 领取/处理/取消/stale。"""

from __future__ import annotations

import datetime as dt
import io
from dataclasses import replace

import pytest

from agent_runtime.extensions import db
from agent_runtime.framework.config import Settings
from agent_runtime.kb_worker import process_claimed_job
from agent_runtime.knowledge.embeddings import EmbeddingUnavailable, FakeEmbeddingProvider
from agent_runtime.knowledge.jobs import claim_job, recover_stale_jobs
from agent_runtime.knowledge.models import KbDocument, KbJob
from tests.conftest import login, register


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def admin_token(client):
    register(client, "jobadmin")
    return login(client, "jobadmin")["access_token"]


@pytest.fixture
def token(client, admin_token):
    register(client, "jobuser")
    return login(client, "jobuser")["access_token"]


@pytest.fixture
def token_b(client, admin_token, token):
    register(client, "jobother")
    return login(client, "jobother")["access_token"]


@pytest.fixture
def fake_embedding(agent_app):
    provider = FakeEmbeddingProvider()
    agent_app.config["EMBEDDING_PROVIDER"] = provider
    return provider


class FailingProvider:
    dim = 1024

    def embed(self, texts):
        raise EmbeddingUnavailable("embedding 服务不可用")


def create_kb(agent_client, token: str, name: str = "任务测试", visibility: str = "private"):
    response = agent_client.post(
        "/api/knowledge/bases",
        json={"name": name, "description": "任务测试", "visibility": visibility},
        headers=auth(token),
    )
    assert response.status_code == 201, response.data
    return response.get_json()


def upload_jobs(agent_client, token: str, kb_id: str, files: list[tuple[str, bytes]]):
    data = {
        "files": [
            (io.BytesIO(content), filename) for filename, content in files
        ]
    }
    return agent_client.post(
        f"/api/knowledge/bases/{kb_id}/documents/jobs",
        data=data,
        headers=auth(token),
        content_type="multipart/form-data",
    )


def process_next(agent_app) -> None:
    with agent_app.app_context():
        job = claim_job()
        assert job is not None
        process_claimed_job(agent_app, job, agent_app.config["AGENT_SETTINGS"])


def job_payload(agent_client, token: str, job_id: str) -> dict:
    response = agent_client.get(f"/api/knowledge/jobs/{job_id}", headers=auth(token))
    assert response.status_code == 200, response.data
    return response.get_json()


def test_async_upload_and_worker_ready(agent_client, agent_app, token, fake_embedding):
    kb = create_kb(agent_client, token)
    response = upload_jobs(
        agent_client,
        token,
        kb["id"],
        [
            ("a.md", "# 政策\n\n退款 15 天".encode()),
            ("b.txt", "纯文本内容".encode()),
        ],
    )
    assert response.status_code == 202, response.data
    jobs = response.get_json()["jobs"]
    assert len(jobs) == 2
    assert all(job["status"] == "queued" for job in jobs)

    process_next(agent_app)
    ready = [job_payload(agent_client, token, job["id"]) for job in jobs]
    assert any(job["status"] == "ready" for job in ready)

    with agent_app.app_context():
        remaining = claim_job()
        assert remaining is not None
        process_claimed_job(agent_app, remaining, agent_app.config["AGENT_SETTINGS"])
    ready = [job_payload(agent_client, token, job["id"]) for job in jobs]
    assert all(job["status"] == "ready" for job in ready)
    assert all(job["attempts"] == 1 for job in ready)
    assert all(job["chunk_count"] > 0 for job in ready)


def test_batch_validation_all_or_nothing(agent_client, agent_app, token):
    kb = create_kb(agent_client, token)
    response = upload_jobs(
        agent_client,
        token,
        kb["id"],
        [("ok.md", b"# ok"), ("bad.png", b"fake")],
    )
    assert response.status_code == 400
    listing = agent_client.get(
        "/api/knowledge/jobs", headers=auth(token)
    ).get_json()
    assert listing["total"] == 0

    agent_app.config["AGENT_SETTINGS"] = replace(Settings(), kb_batch_max_files=1)
    response = upload_jobs(
        agent_client, token, kb["id"], [("a.md", b"# a\n\nbody"), ("b.md", b"# b\n\nbody")]
    )
    assert response.status_code == 400
    assert response.get_json()["error"] == "batch_too_many"

    agent_app.config["AGENT_SETTINGS"] = replace(Settings(), kb_batch_max_bytes=10)
    response = upload_jobs(
        agent_client, token, kb["id"], [("a.md", b"x" * 20)]
    )
    assert response.status_code == 413


def test_duplicate_checksum_is_skipped(agent_client, token, fake_embedding):
    kb = create_kb(agent_client, token)
    payload = b"# duplicate\n\nsame content"
    first = upload_jobs(agent_client, token, kb["id"], [("a.md", payload)])
    assert first.status_code == 202
    second = upload_jobs(agent_client, token, kb["id"], [("b.md", payload)])
    assert second.status_code == 202
    body = second.get_json()
    assert body["jobs"] == []
    assert body["skipped"][0]["reason"] == "exists"
    listing = agent_client.get(
        "/api/knowledge/jobs", headers=auth(token)
    ).get_json()
    assert listing["total"] == 1


def test_list_pagination_filters_and_permissions(
    agent_client, admin_token, token, token_b, fake_embedding
):
    kb = create_kb(agent_client, token)
    for index in range(3):
        response = upload_jobs(
            agent_client,
            token,
            kb["id"],
            [(f"policy-{index}.md", f"# 政策 {index}".encode())],
        )
        assert response.status_code == 202

    page = agent_client.get(
        "/api/knowledge/jobs?limit=2&offset=0", headers=auth(token)
    ).get_json()
    assert len(page["items"]) == 2
    assert page["total"] == 3
    offset = agent_client.get(
        "/api/knowledge/jobs?limit=2&offset=2", headers=auth(token)
    ).get_json()
    assert len(offset["items"]) == 1

    filtered = agent_client.get(
        "/api/knowledge/jobs?status=queued&q=policy-1", headers=auth(token)
    ).get_json()
    assert filtered["total"] == 1
    assert filtered["items"][0]["filename"] == "policy-1.md"

    assert agent_client.get(
        "/api/knowledge/jobs", headers=auth(token_b)
    ).get_json()["total"] == 0
    assert agent_client.get(
        "/api/knowledge/jobs", headers=auth(admin_token)
    ).get_json()["total"] == 3


def test_retry_failed_job(agent_client, agent_app, token, fake_embedding):
    kb = create_kb(agent_client, token)
    job = upload_jobs(
        agent_client, token, kb["id"], [("a.md", b"# retry me\n\nbody")]
    ).get_json()["jobs"][0]

    agent_app.config["EMBEDDING_PROVIDER"] = FailingProvider()
    process_next(agent_app)
    failed = job_payload(agent_client, token, job["id"])
    assert failed["status"] == "failed"
    assert failed["error"]

    retried = agent_client.post(
        f"/api/knowledge/jobs/{job['id']}/retry", headers=auth(token)
    )
    assert retried.status_code == 200
    assert retried.get_json()["status"] == "queued"

    agent_app.config["EMBEDDING_PROVIDER"] = fake_embedding
    process_next(agent_app)
    ready = job_payload(agent_client, token, job["id"])
    assert ready["status"] == "ready", ready
    assert ready["attempts"] == 2
    assert ready["chunk_count"] > 0


def test_cancel_queued_and_running(agent_client, agent_app, token, fake_embedding):
    kb = create_kb(agent_client, token)
    queued = upload_jobs(
        agent_client, token, kb["id"], [("queued.md", b"# queued\n\nbody")]
    ).get_json()["jobs"][0]
    response = agent_client.post(
        f"/api/knowledge/jobs/{queued['id']}/cancel", headers=auth(token)
    )
    assert response.status_code == 200
    assert response.get_json()["status"] == "cancelled"

    running = upload_jobs(
        agent_client, token, kb["id"], [("running.md", b"# running\n\nbody")]
    ).get_json()["jobs"][0]
    with agent_app.app_context():
        job = claim_job()
        assert job is not None
        assert job.id == running["id"]
        running_id = job.id
    response = agent_client.post(
        f"/api/knowledge/jobs/{running['id']}/cancel", headers=auth(token)
    )
    assert response.status_code == 200
    assert response.get_json()["cancel_requested"] is True
    with agent_app.app_context():
        job = db.session.get(KbJob, running_id)
        process_claimed_job(agent_app, job, agent_app.config["AGENT_SETTINGS"])
    cancelled = job_payload(agent_client, token, running["id"])
    assert cancelled["status"] == "cancelled", cancelled
    assert cancelled["chunk_count"] == 0


def test_stale_running_job_is_failed(agent_client, agent_app, token, fake_embedding):
    kb = create_kb(agent_client, token)
    job_data = upload_jobs(
        agent_client, token, kb["id"], [("stale.md", b"# stale\n\nbody")]
    ).get_json()["jobs"][0]
    with agent_app.app_context():
        job = claim_job()
        assert job is not None
        job.started_at = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=2)
        db.session.commit()
        recovered = recover_stale_jobs(replace(Settings(), kb_job_stale_seconds=1))
        assert recovered == 1
    stale = job_payload(agent_client, token, job_data["id"])
    assert stale["status"] == "failed"
    assert "超时" in stale["error"]


def test_invalid_state_transitions(agent_client, agent_app, token, fake_embedding):
    kb = create_kb(agent_client, token)
    job = upload_jobs(
        agent_client, token, kb["id"], [("ready.md", b"# ready\n\nbody")]
    ).get_json()["jobs"][0]
    process_next(agent_app)
    payload = job_payload(agent_client, token, job["id"])
    assert payload["status"] == "ready", payload.get("error")
    retry = agent_client.post(
        f"/api/knowledge/jobs/{job['id']}/retry", headers=auth(token)
    )
    cancel = agent_client.post(
        f"/api/knowledge/jobs/{job['id']}/cancel", headers=auth(token)
    )
    assert retry.status_code == 409
    assert cancel.status_code == 409


def test_shared_job_permissions(agent_client, admin_token, token_b, fake_embedding):
    kb = create_kb(agent_client, admin_token, name="共享任务", visibility="shared")
    job = upload_jobs(
        agent_client, admin_token, kb["id"], [("shared.md", b"# shared\n\nbody")]
    ).get_json()["jobs"][0]
    listing = agent_client.get(
        "/api/knowledge/jobs", headers=auth(token_b)
    ).get_json()
    assert any(item["id"] == job["id"] for item in listing["items"])
    assert agent_client.post(
        f"/api/knowledge/jobs/{job['id']}/retry", headers=auth(token_b)
    ).status_code == 403


def test_worker_without_embedding(agent_client, agent_app, token):
    kb = create_kb(agent_client, token)
    job = upload_jobs(
        agent_client, token, kb["id"], [("no-embed.md", b"# no embed\n\nbody")]
    ).get_json()["jobs"][0]
    agent_app.config["EMBEDDING_PROVIDER"] = None
    agent_app.config["AGENT_SETTINGS"] = replace(Settings(), embedding_base_url="")
    process_next(agent_app)
    failed = job_payload(agent_client, token, job["id"])
    assert failed["status"] == "failed"
    assert "未配置" in failed["error"]


def test_claim_once_per_job(agent_client, agent_app, token, fake_embedding):
    kb = create_kb(agent_client, token)
    upload_jobs(
        agent_client, token, kb["id"], [("a.md", b"# a\n\nbody")]
    )
    upload_jobs(
        agent_client, token, kb["id"], [("b.md", b"# b\n\nbody")]
    )
    with agent_app.app_context():
        first = claim_job()
        second = claim_job()
        third = claim_job()
        assert first is not None and second is not None
        assert first.id != second.id
        assert third is None
