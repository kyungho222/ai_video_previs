"""Jutsu authentication HTTP contract, independent of the generation service."""
from fastapi import APIRouter, HTTPException, Request, Query
from fastapi.responses import RedirectResponse


def create_auth_router(authentication):
    router = APIRouter(prefix='/api/jutsu')

    @router.get('/status')
    async def status(check: bool = False):
        return await authentication.status(check=check)

    @router.get('/events')
    async def events(limit: int = Query(50, ge=1, le=200)):
        return {'events':authentication.client.storage.events(limit), 'timeUnit':'unix_seconds'}

    async def authorization_url():
        try:
            return await authentication.authorize()
        except (TimeoutError, RuntimeError) as error:
            raise HTTPException(503, detail=str(error) or 'Higgsfield 인증 연결 시간이 초과되었습니다.') from None

    @router.get('/connect')
    async def connect():
        url = await authorization_url()
        return RedirectResponse(url or authentication.frontend, status_code=302)

    @router.post('/connect-browser')
    async def connect_browser():
        url = await authorization_url()
        return {'opened':False, 'authorizationUrl':url, 'status':authentication.client.status}

    @router.get('/callback')
    async def callback(request: Request):
        if request.query_params.get('error'):
            authentication.client.storage.record_event('callback', success=False, reason='rejected')
            raise HTTPException(400, detail='Higgsfield 인증이 취소되거나 거절되었습니다. 다시 연결하세요.')
        try:
            authentication.answer(request.query_params.get('code'), request.query_params.get('state'))
        except ValueError as error:
            raise HTTPException(400, detail=str(error)) from None
        return RedirectResponse(authentication.frontend, status_code=302)

    return router
