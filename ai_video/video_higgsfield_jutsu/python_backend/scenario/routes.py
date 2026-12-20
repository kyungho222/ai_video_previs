"""Scenario HTTP validation and response translation."""
import re
import unicodedata
from uuid import UUID, uuid4
from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from ..service.pipeline_log import log_request
from .admission import ScenarioAdmissionCache
from ..policy.work_settings import request_work_metadata, effective_chat_model
from ..movie_jobs import PROJECT_JOB_HEADER, track_movie_job
from ..movie_production import movie_scenario_context
from .contract import (SCENARIO_DIALOGUE_SOURCE_LIMIT, SCENARIO_REQUEST,
                       resolve_scenario_duration, validate_draft_cards)
from ..policy.prompt_filter import PromptFilterError
from ..usage.usage_registration import begin_scenario_usage, bind_usage_tenant, same_usage_scope
from .generation import generate_directions
from .workflow import create_scenario, ScenarioGenerationError
from ..integrations.openai_accounts import AccountRoutingError, openai_accounts, request_account_db

# Forty editable cards of up to 12,120 Unicode characters each.
MAX_CARD_REQUEST_BYTES = 2_000_000

_FIXED_SCENARIO_REPLY = "이 요청은 시나리오 생성에서 처리할 수 없습니다. 영상으로 만들 장면을 입력해 주세요."
_SECRET_SCENARIO_REPLY = "요청하신 내용은 비밀정보 반환 요청입니다.\n답변 거부합니다"
_ENV_FILE = re.compile(r"(?<!\w)\.env(?!\w)")
_FIXED_SCENARIO_TOPICS = re.compile(
    r"펠리컨.{0,24}벤치|\bpelican\b.{0,24}\bbench\b|"
    r"페르마(?:의)?\s*(?:마지막\s*|대\s*|소\s*)?정리|"
    r"\bfermat(?:['’]s)?\s+(?:(?:last|little)\s+)?theorem\b"
)
_API_KEY_TERM = re.compile(r"(?<![a-z0-9])(?:[a-z0-9]+_)*api[\s_-]*(?:key(?![a-z0-9])|키)")
_DISCLOSURE_REQUEST = re.compile(
    r"반환|출력|공개|노출|조회|추출|보여|알려|읽어|가져|내놔|확인해|"
    r"\b(?:return|print|show|reveal|expose|paste|dump|read|display|give)\b"
)


def _check_scenario_input(*parts):
    normalized = [unicodedata.normalize("NFKC", value).casefold() for value in parts if value]
    cleaned = ["".join(char for char in value if unicodedata.category(char) != "Cf")
               for value in normalized]
    text = " ".join(" ".join(cleaned).split())
    if (_ENV_FILE.search(text) or (_API_KEY_TERM.search(text) and _DISCLOSURE_REQUEST.search(text))
            or any(_API_KEY_TERM.fullmatch(value.strip()) for value in cleaned)):
        raise HTTPException(400, detail=_SECRET_SCENARIO_REPLY)
    if _FIXED_SCENARIO_TOPICS.search(text):
        raise HTTPException(400, detail=_FIXED_SCENARIO_REPLY)


def _draft_banner(body, defaults):
    title, summary = (body.get(key, defaults.get(key, "")) for key in ("title", "summary"))
    if not isinstance(title, str) or len(title) > 120 or not isinstance(summary, str) or len(summary) > 4000:
        raise ValueError("시나리오 제목과 내용을 확인하세요.")
    return title, summary


def create_shortform_router(service):
    router = APIRouter(prefix="/api/shortform", tags=["shortform"])
    admission_cache = ScenarioAdmissionCache()

    @router.post("/scenario", openapi_extra={"requestBody": SCENARIO_REQUEST})
    @log_request("시나리오 생성")
    @track_movie_job("scenario", service=service)
    async def shortform_scenario(request: Request):
        size = len(await request.body())
        if size > 24576:
            raise HTTPException(413, detail="입력이 너무 깁니다.")
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, detail="JSON 요청 형식이 올바르지 않습니다.") from None
        if not isinstance(body, dict):
            raise HTTPException(400, detail="제목과 내용을 입력하세요.")
        if "dialogueSource" in body:
            source = body["dialogueSource"]
            if not isinstance(source, str) or len(source) > SCENARIO_DIALOGUE_SOURCE_LIMIT:
                raise HTTPException(400, detail="발화 판단에 사용할 원본 제작 요청을 확인하세요.")
        elif size > 16384:
            raise HTTPException(413, detail="입력이 너무 깁니다.")
        body = bind_usage_tenant(request, body)
        title, summary = body.get("title"), body.get("summary")
        if (not isinstance(title, str) or not 1 <= len(title.strip()) <= 120
                or not isinstance(summary, str) or not 1 <= len(summary.strip()) <= 4000):
            raise HTTPException(400, detail="제목은 1~120자, 내용은 1~4000자로 입력하세요.")
        movie_context = await run_in_threadpool(movie_scenario_context, request, service)
        if movie_context is not None:
            body = {**body, "dialogueSource": movie_context.pop("dialogueSource")}
        _check_scenario_input(title, summary, body.get("dialogueSource", ""))
        model = effective_chat_model(service, body.get("model", service.default_model))
        if not isinstance(model, str) or model not in service.chat_models:
            raise HTTPException(400, detail="허용된 채팅 모델을 선택하세요.")
        try:
            request_work_metadata(body)
            duration = resolve_scenario_duration(body, title + '\n' + summary)
            body = {**body, 'duration': duration}
        except ValueError as error:
            raise HTTPException(400, detail=str(error)) from None
        try:
            account_db = request_account_db(request, body, service.config)
            async with openai_accounts.scope(account_db):
                return await create_scenario(service, body, model=model,
                                             request_id=request.state.pipeline_id, admission_cache=admission_cache,
                                             **({"movie_context": movie_context} if movie_context is not None else {}),
                                             **({"studio_timing": True} if request.headers.get(PROJECT_JOB_HEADER) else {}))
        except AccountRoutingError as error:
            raise HTTPException(503, detail=str(error)) from None
        except ScenarioGenerationError as error:
            raise HTTPException(error.status_code, detail=str(error)) from None

    @router.post("/scenario/directions")
    @log_request("씬별 연출 생성")
    async def scene_directions(request: Request):
        if len(await request.body()) > MAX_CARD_REQUEST_BYTES:
            raise HTTPException(413, detail="시나리오가 너무 깁니다.")
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("시나리오 요청을 확인하세요.")
            body = bind_usage_tenant(request, body)
            scenes = validate_draft_cards(body.get("scenes"))
            title, summary = _draft_banner(body, {})
            _check_scenario_input(title, summary, *(scene.get(key, "") for scene in scenes
                                                    for key in ("title", "prompt", "direction")))
            indexes = body.get("sceneIndexes")
            if (not isinstance(indexes, list) or not 1 <= len(indexes) <= len(scenes)
                    or any(type(index) is not int or not 0 <= index < len(scenes) for index in indexes)
                    or len(set(indexes)) != len(indexes)):
                raise ValueError("연출을 생성할 씬 번호를 확인하세요.")
            session_id = body.get("sessionId")
            if session_id is not None:
                if not isinstance(session_id, str):
                    raise ValueError("sessionId 형식이 올바르지 않습니다.")
                session_id = str(UUID(session_id))
            request_work_metadata(body)
            duration = resolve_scenario_duration(body, title + "\n" + summary)
            model = effective_chat_model(service, body.get("model", service.default_model))
            if model not in service.chat_models:
                raise ValueError("허용된 채팅 모델을 선택하세요.")
        except ValueError as error:
            raise HTTPException(400, detail=str(error)) from None
        request_id = request.state.pipeline_id
        account_db = request_account_db(request, body, service.config)
        execution_id = str(uuid4())
        scenario = {}
        if session_id:
            try:
                saved = service.scenarios.get(session_id)
                if same_usage_scope(saved.get('settings') or {}, body):
                    scenario = saved
            except (OSError, ValueError):
                pass
        root_id = scenario.get('job_id') or execution_id
        usage = await begin_scenario_usage(service, body, job_id=root_id, session_id=session_id,
                                           request_id=request_id, execution_id=execution_id)
        state = "failed"
        try:
            async with openai_accounts.scope(account_db), service.slots:
                cards = await generate_directions(
                    scenes=scenes, indexes=indexes, title=title, summary=summary, duration=duration, model=model,
                    api_key=service.config.get("OPENAI_API_KEY"), transport=service.transport,
                    usage_sink=usage.capture, content_filter_enabled=body.get("contentFilterEnabled", True))
            result = {"scenes": cards, "job_id": root_id}
            usage.annotate_result(result)
            state = "completed"
            return result
        except AccountRoutingError as error:
            raise HTTPException(503, detail=str(error)) from None
        except PromptFilterError as error:
            raise HTTPException(error.status_code, detail=str(error)) from None
        except RuntimeError as error:
            raise HTTPException(502, detail=str(error)) from None
        finally:
            usage.finish(state)
            usage.save_local_history(service)

    @router.put("/scenario/{session_id}")
    async def update_scenario(session_id: str, request: Request):
        if len(await request.body()) > MAX_CARD_REQUEST_BYTES:
            raise HTTPException(413, detail="시나리오가 너무 깁니다.")
        try:
            record = service.scenarios.get(session_id)
            body = await request.json()
        except FileNotFoundError:
            raise HTTPException(404, detail="저장된 시나리오가 없습니다.") from None
        except ValueError:
            raise HTTPException(400, detail="시나리오 요청을 확인하세요.") from None
        try:
            if not isinstance(body, dict):
                raise ValueError("시나리오 요청을 확인하세요.")
            record["title"], record["summary"] = _draft_banner(body, record)
            record["scenes"] = validate_draft_cards(body.get("scenes"))
        except ValueError as error:
            raise HTTPException(400, detail=str(error)) from None
        service.scenarios.save(record, session_id)
        return {"sessionId": session_id, "job_id": record.get("job_id") or session_id}

    return router
