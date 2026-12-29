"""Scenario generation, usage completion and persisted session workflow."""
import time
from uuid import uuid4
from ..service.pipeline_log import logger
from ..policy.prompt_filter import PromptFilterError
from .generation import generate_scenario
from ..usage.ai_usage import MOVIE_SCENARIO, SCENARIO
from ..usage.usage_registration import begin_scenario_usage


class ScenarioGenerationError(RuntimeError):
    """Only admission/model failures are translated to provider HTTP errors."""

    def __init__(self, message, status_code):
        self.status_code = status_code
        super().__init__(message)


async def create_scenario(service, body, *, model, request_id, admission_cache, movie_context=None, studio_timing=False,
                          screenplay_aspect=None):
    title, summary = body["title"], body["summary"]
    session_id = str(uuid4())
    scenario_job_id = session_id
    logger.info('[scenario-voice-link] request=%s job_id=%s · 시나리오 요청 연결', request_id, scenario_job_id)
    usage = await begin_scenario_usage(service, body, job_id=scenario_job_id,
                                       session_id=session_id, request_id=request_id,
                                       job_type=MOVIE_SCENARIO if studio_timing or movie_context else SCENARIO)
    stage_state = 'failed'
    try:
        started = time.monotonic()
        try:
            async with service.slots:
                result = await generate_scenario(
                    title=title.strip(), summary=summary.strip(), model=model,
                    api_key=service.config.get("OPENAI_API_KEY"), transport=service.transport,
                    request_id=request_id,
                    job_id=scenario_job_id,
                    usage_sink=usage.capture,
                    admission_cache=admission_cache,
                    **({"movie_context": movie_context} if movie_context is not None else {}),
                    **({"studio_timing": True} if studio_timing else {}),
                    **({"screenplay_aspect": screenplay_aspect} if screenplay_aspect else {}),
                    content_filter_enabled=body.get("contentFilterEnabled", True),
                    **({"dialogue_source": body["dialogueSource"]} if "dialogueSource" in body else {}),
                    **({'duration': body['duration']} if body.get('duration') is not None else {}),
                )
        except PromptFilterError as error:
            raise ScenarioGenerationError(str(error), error.status_code) from None
        except RuntimeError as error:
            raise ScenarioGenerationError(str(error), 502) from None
        logger.info("[요청 %s] 시나리오 생성 완료 · 씬 %d개 · %.2f초",
                    request_id, len(result["scenes"]), time.monotonic() - started)
        result["sessionId"] = service.scenarios.save({
            "job_id": scenario_job_id,
            **usage.snapshot_fields,
            "title": title.strip(), "summary": summary.strip(), "scenes": result["scenes"],
            **({"movieProduction": movie_context} if movie_context is not None else {}),
            "settings": {"model": model, "db_name": body.get("db_name", ""),
                         "chatbotid": body.get("chatbotid", ""),
                         **({"mb_id": usage.context["mb_id"]} if usage.context.get("mb_id") else {}),
                         **({'duration': body['duration']} if body.get('duration') is not None else {})},
        }, session_id=session_id)
        if movie_context is not None:
            result["movieProduction"] = movie_context
        result['job_id'] = scenario_job_id
        logger.info('[scenario-voice-link] request=%s job=%s session=%s scenes=%d',
                    request_id,scenario_job_id,session_id,len(result['scenes']))
        usage.annotate_result(result)
        stage_state = 'completed'
        return result
    finally:
        usage.finish(stage_state)
        usage.save_local_history(service)
