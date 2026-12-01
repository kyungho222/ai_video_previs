"""Application assembly; API handlers and services live in api/."""

from ai_video.video_higgsfield_jutsu.python_backend.api.console.router import create_local_console_router
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from ai_video.video_higgsfield_jutsu.python_backend.api.router import create_api_router
from ai_video.video_higgsfield_jutsu.python_backend.shared.settings import CONSOLE_ASSETS, DEFAULT_CORS_ORIGINS, DEFAULT_CORS_ORIGIN_REGEX


def create_app(**options):
    router = create_api_router(**options)
    app = FastAPI()
    app.state.video = router.video
    app.state.wan = router.video
    app.include_router(router)

    @app.middleware("http")
    async def check_host(request: Request, call_next):
        if request.url.hostname not in router.service.hosts:
            return JSONResponse({"detail": "허용되지 않은 호스트입니다."}, status_code=403)
        return await call_next(request)

    app.include_router(create_local_console_router(router.service.root / "public"))


    return app
