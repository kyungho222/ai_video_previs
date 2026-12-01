"""HTTP routes for generating shortform scenarios."""

from fastapi import APIRouter, HTTPException, Request
from ai_video.video_higgsfield_jutsu.python_backend.shared.pipeline_log import log_request
from ai_video.video_higgsfield_jutsu.python_backend.safety.prompt_filter import PromptFilterError
from ai_video.video_higgsfield_jutsu.python_backend.scenario.shortform_scenario import generate_scenario
from ai_video.video_higgsfield_jutsu.python_backend.scenario.service import ScenarioService
from ai_video.video_higgsfield_jutsu.python_backend.scenario.session_workflow import ScenarioInputError, validate_outline
from ai_video.video_higgsfield_jutsu.python_backend.usage.usage_registration import begin_scenario_usage
from ai_video.video_higgsfield_jutsu.python_backend.shared.work_settings import (
    request_work_metadata,
    effective_chat_model,
)


SCENARIO_REQUEST = {
    "required": True,
    "content": {
        "application/json": {
            "schema": {
                "type": "object",
                "required": ["title", "summary"],
                "properties": {
                    "title": {"type": "string", "minLength": 1, "maxLength": 120},
                    "summary": {"type": "string", "minLength": 1, "maxLength": 4000},
                    "model": {"type": "string", "description": "Defaults to the configured chat model."},
                    "db_name": {"type": "string"},
                    "chatbotid": {"anyOf": [{"type": "string"}, {"type": "integer"}]},
                },
            },
        },
    },
}


def create_shortform_router(service):
    router = APIRouter(prefix="/api/shortform", tags=["shortform"])
    # Resolve providers at invocation time, as the original route did. This also
    # lets test/application overrides installed after router creation take effect.
    workflow = ScenarioService(
        service, generate=lambda **kwargs: generate_scenario(**kwargs),
        begin_usage=lambda *args, **kwargs: begin_scenario_usage(*args, **kwargs),
    )

    @router.post("/scenario", openapi_extra={"requestBody": SCENARIO_REQUEST})
    @log_request("시나리오 생성")
    async def shortform_scenario(request: Request):
        if len(await request.body()) > 16384:
            raise HTTPException(413, detail="입력이 너무 깁니다.")
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, detail="JSON 요청 형식이 올바르지 않습니다.") from None
        try:
            validate_outline(body)
        except ValueError as error:
            raise HTTPException(400, detail=str(error)) from None
        model = effective_chat_model(service, body.get("model", service.default_model))
        if not isinstance(model, str) or model not in service.chat_models:
            raise HTTPException(400, detail="허용된 채팅 모델을 선택하세요.")
        try:
            request_work_metadata(body)
        except ValueError as error:
            raise HTTPException(400, detail=str(error)) from None
        try:
            return await workflow.generate(body, model=model, request_id=request.state.pipeline_id)
        except PromptFilterError as error:
            raise HTTPException(error.status_code, detail=str(error)) from None
        except RuntimeError as error:
            raise HTTPException(502, detail=str(error)) from None

    @router.get("/scenario/{session_id}/prompts")
    async def scenario_prompts(session_id: str):
        try:
            return workflow.prompts(session_id)
        except FileNotFoundError:
            raise HTTPException(404, detail="저장된 시나리오가 없습니다.") from None
        except ValueError:
            raise HTTPException(400, detail="시나리오 ID를 확인하세요.") from None

    @router.put("/scenario/{session_id}")
    async def update_scenario(session_id: str, request: Request):
        if len(await request.body()) > 32768:
            raise HTTPException(413, detail="시나리오가 너무 깁니다.")
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, detail="시나리오 요청을 확인하세요.") from None
        try:
            return workflow.update(session_id, body)
        except FileNotFoundError:
            raise HTTPException(404, detail="저장된 시나리오가 없습니다.") from None
        except ScenarioInputError as error:
            raise HTTPException(400, detail=str(error)) from None
        except ValueError:
            raise HTTPException(400, detail="시나리오 요청을 확인하세요.") from None

    return router
