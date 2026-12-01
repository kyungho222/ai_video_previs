"""Single production previs entry point: Python-owned scene_pipeline."""
import time
from ai_video.jutsu_auth import AuthenticationManager
from ai_video.video_higgsfield_jutsu.python_backend.previs.planning import scene_pipeline
from ai_video.video_higgsfield_jutsu.python_backend.previs.execution.remote_tools import load_workflow_instructions


class JutsuAgent:
    def __init__(self, client, api_key, model="gpt-6.1-terra", transport=None, *, authentication=None):
        self.client = client
        self.api_key = api_key
        self.model = model
        self.transport = transport
        self.authentication = authentication if authentication is not None else AuthenticationManager(client)


    async def run(self, job, history, emit):
        return await scene_pipeline.run(self, job, history, emit)

    async def _connect(self, job, emit):
        started = time.monotonic()
        try:
            await self.authentication.require_ready()
        finally:
            emit("log", f"[previs-timing] Higgsfield 연결 확인: {time.monotonic() - started:.2f}초")
        if not self.api_key:
            raise RuntimeError("OPENAI_API_KEY가 설정되지 않았습니다. .env를 확인하세요.")
        job["workflowInstructions"] = await load_workflow_instructions(self.client, emit)
        emit("checkpoint", None)

