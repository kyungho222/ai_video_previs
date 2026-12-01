"""Application workflow for generation, usage finalization and session changes."""
import time
from uuid import uuid4

from ai_video.video_higgsfield_jutsu.python_backend.shared.pipeline_log import logger
from .session_workflow import (
    create_record, edit_record, generation_result, prompt_view, validate_outline,
)
from .scenario_session import scenario_prompt


class ScenarioService:
    def __init__(self, runtime, *, generate, begin_usage):
        self.runtime = runtime
        self._generate = generate
        self._begin_usage = begin_usage

    async def generate(self, body, *, model, request_id):
        title, summary = validate_outline(body)
        session_id, job_id = str(uuid4()), str(uuid4())
        usage = await self._begin_usage(self.runtime, body, job_id=job_id,
                                        session_id=session_id, request_id=request_id)
        state = 'failed'
        try:
            started = time.monotonic()
            async with self.runtime.slots:
                result = await self._generate(
                    title=title, summary=summary, model=model,
                    api_key=self.runtime.config.get('OPENAI_API_KEY'),
                    transport=self.runtime.transport, request_id=request_id, usage_sink=usage.capture,
                )
            logger.info('[요청 %s] 시나리오 생성 완료 · 씬 %d개 · %.2f초',
                        request_id, len(result['scenes']), time.monotonic() - started)
            record = create_record(result, body, model=model, job_id=job_id,
                                   usage_fields=usage.snapshot_fields)
            saved_id = self.runtime.scenarios.save(record, session_id=session_id)
            public = generation_result(result, record, saved_id)
            usage.annotate_result(public)
            state = 'completed'
            return public
        finally:
            usage.finish(state)

    def prompts(self, session_id):
        return prompt_view(self.runtime.scenarios.get(session_id), session_id)

    def update(self, session_id, body):
        record = edit_record(self.runtime.scenarios.get(session_id), body)
        self.runtime.scenarios.save(record, session_id)
        return {'sessionId': session_id, 'displayPrompt': scenario_prompt(record)}
