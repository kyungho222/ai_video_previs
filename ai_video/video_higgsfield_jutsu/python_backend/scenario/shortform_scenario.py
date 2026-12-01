"""Expand an outline once; execution design belongs to the previs stage."""
import logging
import re
import httpx
from ai_video.ai_trace import AI_TRACE_SINK, merge_exchanges
# Keep the previous contract imports available to existing callers.
from .response_adapter import ADMISSION_SCHEMA, SCENARIO_FORMAT, check_admission, adapt_response
from .prompt_builder import SCENARIO_INSTRUCTIONS, build_scenario_request
from ai_video.video_higgsfield_jutsu.python_backend.shared.model_client import request_openai
from ai_video.video_higgsfield_jutsu.python_backend.usage.ai_usage import report_usage
from ai_video.video_higgsfield_jutsu.python_backend.shared.pipeline_log import logger
from ai_video.video_higgsfield_jutsu.python_backend.safety.prompt_filter import check_local_terms

# Kept for callers/tests reading legacy display-only output.
OUTPUT_SETTING = re.compile(
    r"화면\s*비율\s*[:：]?\s*\d{1,2}\s*[:：]\s*\d{1,2}\b"
    r"|(?<=[,·;])\s*(?:16\s*[:：]\s*9|9\s*[:：]\s*16|1\s*[:：]\s*1|4\s*[:：]\s*3|3\s*[:：]\s*4)(?=\s*[,·;.!?]|\s*$)"
    r"|(?:영상\s*)?전체\s*(?:길이\s*)?[:：]?\s*\d+(?:\.\d+)?\s*(?:초|seconds?\b)"
    r"|(?<=[,·;])\s*\d+(?:\.\d+)?\s*(?:초|seconds?\b)(?=\s*[,·;.!?]|\s*$)", re.I)
def clean_scene_output(text):
    text = OUTPUT_SETTING.sub('', ' '.join(text.split()))
    return re.sub(r'(?:\s*[,·;])+\s*(?=[.!?]|$)', '', text).strip()


async def generate_scenario(*, title, summary, model, api_key, transport, request_id=None, usage_sink=None,
                            admission_cache=None):
    # Admission and story expansion share one provider request. Editing and
    # projection are Python operations, never additional generation requests.
    check_local_terms(title + '\n' + summary)
    usage, exchanges = [], []
    parent_sink = AI_TRACE_SINK.get()

    def capture(row):
        usage.append(row)
        report_usage(usage_sink, row)

    def trace(row):
        nonlocal exchanges
        exchanges = merge_exchanges(exchanges, [row])
        if parent_sink is not None:
            parent_sink(row)

    token = AI_TRACE_SINK.set(trace)
    try:
        body = build_scenario_request(model, title, summary, SCENARIO_FORMAT)
        logger.info('[요청 %s] 시나리오 통합 생성 시작 · 검사·구체화 1회 · 모델 %s', request_id, model)
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(90, connect=10), transport=transport, follow_redirects=False,
        ) as http:
            response = await request_openai(
                http, api_key, 'responses', body,
                lambda _kind, value: logging.getLogger(__name__).info('%s', value),
                stage_label='숏폼 시나리오 통합 생성', usage_sink=capture,
                allow_fallback=False, max_attempts=1,
            )
        result = adapt_response(response, source=summary)
        call_audit = {
            'httpCalls': len(exchanges),
            'successfulCalls': sum(x.get('status') == 'completed' for x in exchanges),
            'source': 'provider_http_trace', 'retryEnabled': False, 'fallbackEnabled': False,
        }
        return {**result, 'ai_usage': usage, 'aiExchanges': exchanges, 'callAudit': call_audit}
    finally:
        AI_TRACE_SINK.reset(token)
        logger.info('[요청 %s] 시나리오 실제 API 호출 · %d회 · 완료 %d회', request_id, len(exchanges),
                    sum(x.get('status') == 'completed' for x in exchanges))
