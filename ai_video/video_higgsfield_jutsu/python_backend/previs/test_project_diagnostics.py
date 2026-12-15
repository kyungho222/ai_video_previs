import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from ai_video.model_gateway.routing import _error_diagnostics
from . import projects


def test_luna_incomplete_diagnostics_include_reason_and_output_limit():
    response = httpx.Response(200, json={
        "status": "incomplete",
        "incomplete_details": {"reason": "max_output_tokens"},
        "usage": {"output_tokens": 1800},
    })
    detail, _, _ = _error_diagnostics(response, {"max_output_tokens": 1800})
    assert "max_output_tokens" in detail
    assert "1800/1800" in detail


def test_project_tool_error_is_recorded_without_resubmission(monkeypatch):
    calls = []

    async def call(name, arguments):
        calls.append(name)
        if name.endswith("create_project"):
            return {
                "isError": True,
                "structuredContent": {"error": {
                    "code": "PROJECT_LIMIT_REACHED", "status": 429,
                    "message": "Bearer private-value",
                }},
                "content": [],
            }
        return {"structuredContent": {"ok": True, "projects": [], "nextCursor": "next"}}

    client = SimpleNamespace(
        status={"state": "connected"}, call=call,
        definitions=[{"name": "scene_builder_3d_" + kind} for kind in ("create_project", "list_projects")],
    )
    monkeypatch.setattr(projects, "PROJECT_LOOKUP_DELAYS", (0,))
    monkeypatch.setattr(projects, "PROJECT_LOOKUP_PAGE_LIMIT", 1)
    log = []
    job = {"id": "example"}
    with pytest.raises(RuntimeError, match="프로젝트 생성 여부"):
        asyncio.run(projects.ensure_project(client, job, lambda kind, value: log.append((kind, value))))
    assert calls == ["scene_builder_3d_create_project", "scene_builder_3d_list_projects"]
    stored = json.dumps(job["projectCreation"], ensure_ascii=False)
    assert "PROJECT_LIMIT_REACHED" in stored and "429" in stored
    assert "private-value" not in stored
    assert any("다음 페이지 있음" in str(value) for kind, value in log if kind == "log")


def test_project_create_response_without_id_records_field_layout():
    async def call(name, arguments):
        if name.endswith("create_project"):
            return {"structuredContent": {"ok": True, "project": {"id": 12}}}
        return {"structuredContent": {"ok": True, "projects": [{"name": arguments_name, "id": "remote-id"}]}}

    arguments_name = "Previs-example"
    client = SimpleNamespace(
        status={"state": "connected"}, call=call,
        definitions=[{"name": "scene_builder_3d_" + kind} for kind in ("create_project", "list_projects")],
    )
    job = {"id": "example"}
    result = asyncio.run(projects.ensure_project(client, job, lambda *_: None))
    assert result == "remote-id"
    assert job["projectCreation"]["confirmationSource"] == "list_projects"
    assert job["projectCreation"]["createDiagnostic"]["idFieldTypes"]["project.id"] == "int"
