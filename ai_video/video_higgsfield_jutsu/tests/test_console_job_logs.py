import asyncio
import logging
from uuid import uuid4

from fastapi import FastAPI
import httpx
import pytest

from ai_video.video_higgsfield_jutsu.python_backend.app import create_api_router
from ai_video.video_higgsfield_jutsu.python_backend.service.console_job_logs import ConsoleJobLogs
from ai_video.video_higgsfield_jutsu.python_backend.service.pipeline_log import logger


def test_console_job_logs_scope_and_omit_raw_details():
    first, second = str(uuid4()), str(uuid4())
    logs = ConsoleJobLogs()

    async def work(message):
        await asyncio.sleep(0)
        logger.warning("[model-routing] retry · detail=%s", message)

    async def run():
        await asyncio.gather(logs.run(first, work, "secret-token-one"),
                             logs.run(second, work, "https://example.com/?signature=two"))

    logger.addHandler(logs)
    try:
        asyncio.run(run())
        logger.error("[작업 %s] 영상 생성 실패 · raw secret", first)
    finally:
        logger.removeHandler(logs)
    assert [x["message"] for x in logs.recent(first)] == ["같은 모델로 재시도", "생성 실패"]
    assert [x["message"] for x in logs.recent(second)] == ["같은 모델로 재시도"]
    assert "secret" not in str(logs.recent(first))
    assert "signature" not in str(logs.recent(second))


@pytest.mark.parametrize(("mode", "address", "host", "enabled"), [
    ("local", "127.0.0.1", "localhost", True),
    ("local", "192.0.2.1", "localhost", False),
    ("local", "127.0.0.1", "example.com", False),
    ("server", "127.0.0.1", "localhost", False),
])
def test_workload_log_snapshot_is_local_only(tmp_path, monkeypatch, mode, address, host, enabled):
    monkeypatch.setenv("PREVIS_STORAGE_MODE", "server")
    monkeypatch.delenv("CONSOLE_LOCAL_JOB_LOGS", raising=False)
    monkeypatch.setenv("JUTSU_FRONTEND_URL", "http://127.0.0.1:9000" if mode == "local" else "https://example.com")
    router = create_api_router(root=tmp_path)
    app = FastAPI()
    app.include_router(router)
    job_id = str(uuid4())
    if router.service.console_job_logs:
        record = logging.LogRecord("uvicorn.error", logging.INFO, "", 1,
                                   "job=%s [previs-render] sensitive detail", (job_id,), None)
        router.service.console_job_logs.handle(record)

    async def fetch():
        transport = httpx.ASGITransport(app=app, client=(address, 34567))
        async with httpx.AsyncClient(transport=transport, base_url=f"http://{host}") as client:
            return await client.get("/api/console/workload", params={"logJobId": job_id})

    response = asyncio.run(fetch())
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    if enabled:
        assert data["jobLogsEnabled"] is True
        assert [x["message"] for x in data["jobLogEvents"]] == ["프리비즈 렌더링"]
        assert "sensitive" not in response.text
    else:
        assert "jobLogEvents" not in data
        assert "jobLogsEnabled" not in data
