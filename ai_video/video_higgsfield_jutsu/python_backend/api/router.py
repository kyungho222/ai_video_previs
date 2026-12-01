"""Compose feature routers and own the shared API lifespan/origin checks."""

from fastapi.routing import APIRoute
import asyncio
from contextlib import asynccontextmanager
from ai_video.jutsu_auth import create_auth_router
from fastapi import APIRouter, Depends, HTTPException, Request
from ai_video.video_higgsfield_jutsu.python_backend.api.scenario.router import create_shortform_router
from ai_video.video_higgsfield_jutsu.python_backend.shared.settings import DEFAULT_ROOT
from ai_video.video_higgsfield_jutsu.python_backend.api.service import Service
from ai_video.video_higgsfield_jutsu.python_backend.api.previs.router import create_previs_router
from ai_video.video_higgsfield_jutsu.python_backend.api.history.router import create_history_router
from ai_video.video_higgsfield_jutsu.python_backend.api.media.router import create_media_router
from ai_video.video_higgsfield_jutsu.python_backend.api.video.router import create_video_router


def create_api_router(*, root=DEFAULT_ROOT, python_client=None, agent=None, transport=None, repositories=None):
    service = Service(root, python_client, agent, transport, repositories)

    @asynccontextmanager
    async def lifespan(app):
        maintenance = asyncio.create_task(service.maintain_media())
        service.tasks.add(maintenance)
        service.auth.start()
        usage_delivery = asyncio.create_task(service.usage_database.run())
        service.tasks.add(usage_delivery)
        for job in video_router.manager.store.unfinished():
            video_router.manager.ensure(job)
        try:
            yield
        finally:
            await service.close()

    async def validate_origin(request: Request):
        origin = request.headers.get("origin")
        if (
            origin
            and origin not in service.origins
            and not service.origin_pattern.fullmatch(origin)
        ):
            raise HTTPException(403, detail="허용되지 않은 요청 출처입니다.")

    router = APIRouter(lifespan=lifespan, dependencies=[Depends(validate_origin)])
    router.service = service
    router.include_router(create_shortform_router(service))
    video_router = create_video_router(service)
    router.include_router(video_router)
    router.video = video_router.manager
    router.wan = router.video
    router.include_router(create_auth_router(service.auth))
    router.include_router(create_previs_router(service))
    router.include_router(create_history_router(service, video_router.manager))
    router.include_router(create_media_router(service))
    return router


def include_api_aliases(app, previs):
    clean_paths = {
        "/api/jutsu/status": "/AI_video/jutsu/status",
        "/api/jutsu/connect": "/AI_video/jutsu/connect",
        "/api/jutsu/connect-browser": "/AI_video/jutsu/connect-browser",
        "/api/jutsu/callback": "/AI_video/jutsu/callback",
        "/api/chat": "/AI_video/jutsu/previs",
        "/api/jobs/{job_id}": "/AI_video/jobs/{job_id}",
        "/api/jobs/{job_id}/media/{index}": "/AI_video/jobs/{job_id}/media/{index}",
        "/api/recovered": "/AI_video/results",
        "/api/recovered/{filename}": "/AI_video/results/{filename}",
    }
    for route in previs.routes:
        if isinstance(route, APIRoute):
            for path in ("/AI_video/jutsu" + route.path, clean_paths.get(route.path)):
                if path:
                    app.router.add_api_route(
                        path,
                        route.endpoint,
                        methods=sorted(route.methods),
                        status_code=route.status_code,
                        dependencies=route.dependencies,
                        response_model=route.response_model,
                        include_in_schema=True,
                        route_class_override=type(route),
                    )
