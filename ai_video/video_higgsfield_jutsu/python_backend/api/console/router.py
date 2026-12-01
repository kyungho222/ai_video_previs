"""Health and local console HTTP routes."""

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from ai_video.video_higgsfield_jutsu.python_backend.shared.settings import CONSOLE_ASSETS


def create_console_router(public):
    router = APIRouter()
    @router.get("/health", include_in_schema=False)
    async def health():
        # Process health only. Does not start authentication or call providers/DB.
        return {"status": "ok", "runtime": "python"}
    @router.get("/", include_in_schema=False)
    @router.get("/jutsu-remote.html", include_in_schema=False)
    @router.get("/previs-console01.html", include_in_schema=False)
    async def console():
        return FileResponse(public / "previs-console01.html", headers={"Cache-Control": "no-store"})
    for name in CONSOLE_ASSETS:

        def asset_endpoint(filename):
            async def serve():
                return FileResponse(public / filename, headers={"Cache-Control": "no-store"})

            return serve

        router.add_api_route(
            "/" + name, asset_endpoint(name), methods=["GET"], include_in_schema=False
        )

    return router


def create_local_console_router(public):
    router = APIRouter()
    files = {
        "/": "previs-console01.html",
        "/previs-console01.html": "previs-console01.html",
        **{"/" + name: name for name in CONSOLE_ASSETS},
        "/higgsfield-previs-console.html": "higgsfield-previs-console.html",
        "/higgsfield-previs-console.js": "higgsfield-previs-console.js",
        "/higgsfield-previs-console.css": "higgsfield-previs-console.css",
        "/higgsfield-previs-config.js": "higgsfield-previs-config.js",
    }
    @router.get("/{path:path}")
    async def static(path: str):
        filename = files.get("/" + path)
        if not filename or not (public / filename).is_file():
            raise HTTPException(404, detail="페이지를 찾을 수 없습니다.")
        return FileResponse(
            public / filename,
            headers={"cache-control": "no-store", "x-content-type-options": "nosniff"},
        )

    return router
