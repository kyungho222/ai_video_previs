"""Design-sheet endpoints; no image content is fetched by metadata reads."""
import asyncio
from fastapi import APIRouter, HTTPException, Query

from .stylesheet_assets import StylesheetCatalog, StylesheetError


def create_stylesheet_router(config, assets):
    router = APIRouter()
    catalog = StylesheetCatalog(config, assets)
    slots = asyncio.Semaphore(2)
    router.catalog = catalog
    router.import_slots = slots

    @router.get('/api/video/stylesheets')
    async def list_stylesheets(role: str | None = None, offset: int = Query(0, ge=0),
                              limit: int = Query(60, ge=1, le=100), q: str = Query('', max_length=100)):
        try:
            async with slots:
                return await asyncio.to_thread(catalog.list, role=role, offset=offset, limit=limit, query=q)
        except StylesheetError as error:
            raise HTTPException(error.status, detail=str(error)) from None

    @router.post('/api/video/stylesheets/{stylesheet_id}/import', status_code=201)
    async def import_stylesheet(stylesheet_id: int):
        try:
            async with slots:
                return await asyncio.to_thread(catalog.import_asset, stylesheet_id)
        except StylesheetError as error:
            raise HTTPException(error.status, detail=str(error)) from None
        except ValueError:
            raise HTTPException(400, detail='올바른 JSON 요청을 전달하세요.') from None

    return router
