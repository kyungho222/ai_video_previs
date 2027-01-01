"""Session login for the local and production consoles."""

from collections import deque
from html import escape
from pathlib import Path
import re
from secrets import compare_digest, token_urlsafe
from time import monotonic
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse


LOGIN = '/console/login'
LOGOUT = '/console/logout'
COOKIE = 'previs_local_session'
SESSION_SECONDS = 8 * 60 * 60
LOOPBACK_HOSTS = {'127.0.0.1', 'localhost', '::1'}
LOCAL_PAGES = {
    '/', '/previs-console01.html', '/previs-console-dev.html', '/jutsu-remote.html',
    '/movie-creator.html', '/asset-creator.html', '/voice-creator.html',
    '/previs-design-inspector.html',
}
INSPECTOR_ASSETS = {
    '/previs-design-inspector.html', '/previs-design-inspector.css', '/previs-design-inspector.js',
    '/workspace-shortcuts.css', '/workspace-shortcuts.js',
}
INSPECTOR_API = '/api/previs/design-inspector'
INSPECTOR_ID = r'[a-f0-9-]{36}'
INSPECTOR_READ = re.compile(rf'{INSPECTOR_API}/(?:{INSPECTOR_ID}|rendered/{INSPECTOR_ID}(?:/media/\d+)?)')
INSPECTOR_RENDER = re.compile(rf'{INSPECTOR_API}/{INSPECTOR_ID}/render')
NO_CACHE = {'Cache-Control': 'no-store'}
HANDOFF = re.compile(r'/api/history-handoff(?:/[^/]+/[^/]+(?:/media/\d+)?)?')
HANDOFF_ACK = re.compile(r'/api/history-handoff/[^/]+/[^/]+/ack')
CALLBACKS = {'/api/jutsu/callback', '/AI_video/jutsu/api/jutsu/callback', '/AI_video/jutsu/callback'}


def local_console_password(path: Path) -> str:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with path.open('x', encoding='ascii') as stream:
            stream.write(token_urlsafe(24) + '\n')
    except FileExistsError:
        pass
    password = path.read_text(encoding='utf-8').strip()
    if not 1 <= len(password.encode('utf-8')) <= 256:
        raise RuntimeError('The local console password file must contain a password of 1 to 256 bytes.')
    return password


def _page(target, *, base='', message='', status=200, signed_in=False):
    next_value = escape(target, quote=True)
    href = escape(base + target, quote=True)
    login = escape(base + LOGIN, quote=True)
    logout = escape(base + LOGOUT, quote=True)
    title = '제작 콘솔' if base else '로컬 프리비즈 콘솔'
    contents = (
        f'<p><a href="{href}">콘솔 열기</a></p>'
        f'<form method="post" action="{logout}"><button>로그아웃</button></form>'
        if signed_in else
        f'''<form method="post" action="{login}">
        <input type="hidden" name="next" value="{next_value}">
        <label>ID<input name="username" autocomplete="username" maxlength="64" required autofocus></label>
        <label>비밀번호<input type="password" name="password" autocomplete="current-password" maxlength="256" required></label>
        <button>콘솔 열기</button></form>'''
    )
    return HTMLResponse(f'''<!doctype html>
<html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
body{{margin:0;background:#151d29;color:#e6edf7;font:16px system-ui,sans-serif}}
main{{box-sizing:border-box;max-width:440px;margin:40px auto;padding:24px}}
form,label{{display:grid;gap:8px}}form{{gap:16px}}
input,button{{font:inherit;padding:10px;border:1px solid #657690;border-radius:6px}}
input{{color:inherit;background:#202e42}}button{{background:#a9c9ff;color:#162237}}
a{{color:#a9c9ff}}
</style><main><h1>{title}</h1>
<p role="status">{escape(message)}</p>{contents}</main></html>''', status_code=status,
        headers={**NO_CACHE, 'Content-Security-Policy':
                 "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'",
                 'X-Content-Type-Options': 'nosniff'})


def _target(value, *, production=False):
    path = (value or '').partition('?')[0]
    if path in LOCAL_PAGES:
        if production and len(value) <= 1024 and not any(ord(char) < 32 for char in value):
            return value
        return path
    return '/previs-console01.html'


def install_local_console_access(app, *, read_password, read_username=lambda: 'admin',
                                 public_url='', asset_database=None):
    production = bool(public_url)
    public = urlsplit(public_url)
    base = public.path.rstrip('/')
    public_origin = f'https://{public.netloc}'
    cookie = '__Host-previs_console' if production else COOKIE
    sessions = {}
    attempts = deque()

    def page(target, **kwargs):
        return _page(target, base=base, **kwargs)

    @app.middleware('http')
    async def local_console_access(request: Request, call_next):
        if not production and (not request.client or request.client.host not in LOOPBACK_HOSTS
                or request.url.hostname not in LOOPBACK_HOSTS
                or any(header in request.headers for header in ('forwarded', 'x-forwarded-for', 'x-forwarded-host'))):
            return JSONResponse({'detail': '로컬 접속만 허용됩니다.'}, status_code=403, headers=NO_CACHE)

        path, method = request.url.path, request.method
        if production and base and (path == base or path.startswith(base + '/')):
            path = path[len(base):] or '/'
        if path == '/health' and method in ('GET', 'HEAD'):
            return await call_next(request)
        if production:
            api_path = path.removeprefix('/AI_video/jutsu') if path.startswith('/AI_video/jutsu/api/') else path
            if ((method in ('GET', 'HEAD') and (path in CALLBACKS or HANDOFF.fullmatch(api_path)))
                    or (method == 'POST' and HANDOFF_ACK.fullmatch(api_path))):
                return await call_next(request)
            if request.url.netloc != public.netloc:
                return JSONResponse({'detail': '운영 콘솔 주소로 접속하세요.'}, status_code=403, headers=NO_CACHE)

        origin = request.headers.get('origin')
        own_origin = public_origin if production else f'{request.url.scheme}://{request.url.netloc}'
        if origin not in (None, own_origin) or (
                method not in ('GET', 'HEAD') and (request.headers.get('sec-fetch-site') == 'cross-site'
                or (production and origin != own_origin))):
            return JSONResponse({'detail': '허용되지 않은 요청 출처입니다.'}, status_code=403, headers=NO_CACHE)

        if not production and method in ('GET', 'HEAD') and (path in INSPECTOR_ASSETS or INSPECTOR_READ.fullmatch(path)):
            return await call_next(request)
        if not production and method == 'POST' and (path == INSPECTOR_API or INSPECTOR_RENDER.fullmatch(path)):
            if any(header in request.headers for header in ('x-movie-job-id', 'x-movie-clip-id', 'sessionid')):
                return JSONResponse({'detail': '설계 확인 페이지에는 별도 시나리오를 입력하세요.'},
                                    status_code=400, headers=NO_CACHE)
            return await call_next(request)

        supplied = request.cookies.get(cookie, '')
        now = monotonic()
        signed_in = sessions.get(supplied, 0) > now

        if path == LOGIN and method == 'GET':
            return page(_target(request.query_params.get('next'), production=production), signed_in=signed_in)

        if path == LOGIN and method == 'POST':
            if request.headers.get('content-type', '').split(';', 1)[0].strip() != 'application/x-www-form-urlencoded':
                return page(_target(None), message='로그인 양식을 사용하세요.', status=415)
            data = bytearray()
            async for chunk in request.stream():
                if len(data) + len(chunk) > 2048:
                    return page(_target(None), message='로그인 입력이 너무 깁니다.', status=413)
                data.extend(chunk)
            try:
                fields = parse_qs(data.decode('utf-8'), max_num_fields=3, keep_blank_values=True)
            except (ValueError, UnicodeError):
                return page(_target(None), message='로그인 양식을 확인하세요.', status=400)
            target = _target(fields.get('next', [''])[0], production=production)
            while attempts and now - attempts[0] >= 60:
                attempts.popleft()
            if len(attempts) >= 5:
                return page(target, message='로그인 시도가 많습니다. 잠시 후 다시 시도하세요.', status=429)
            username = fields.get('username', [''])
            password = fields.get('password', [''])
            try:
                expected_username = read_username().strip().casefold().encode('utf-8')
                expected = read_password().encode('utf-8')
            except (OSError, RuntimeError, UnicodeError):
                return page(target, message='콘솔 로그인 설정을 읽을 수 없습니다.', status=503)
            if (len(username) != 1 or not expected_username
                    or not compare_digest(username[0].strip().casefold().encode('utf-8'), expected_username)
                    or len(password) != 1
                    or not compare_digest(password[0].strip().encode('utf-8'), expected)):
                attempts.append(now)
                return page(target, message='ID 또는 비밀번호가 일치하지 않습니다.', status=401)
            attempts.clear()
            if production:
                for expired in [key for key, expires in sessions.items() if expires <= now]:
                    sessions.pop(expired)
                sessions.pop(supplied, None)
                if len(sessions) >= 256:
                    sessions.pop(next(iter(sessions)))
            else:
                sessions.clear()
            token = token_urlsafe(32)
            sessions[token] = now + SESSION_SECONDS
            response = RedirectResponse(base + target, status_code=303, headers=NO_CACHE)
            response.set_cookie(cookie, token, max_age=SESSION_SECONDS, httponly=True, samesite='lax',
                                secure=production or request.url.scheme == 'https')
            return response

        if not signed_in:
            if method in ('GET', 'HEAD') and path in LOCAL_PAGES:
                destination = path + ('?' + request.url.query if production and request.url.query else '')
                return RedirectResponse(base + LOGIN + '?' + urlencode({'next': _target(destination, production=production)}),
                                        status_code=303, headers=NO_CACHE)
            detail = '제작 콘솔 로그인이 필요합니다.' if production else '로컬 콘솔 로그인이 필요합니다.'
            return JSONResponse({'detail': detail}, status_code=401, headers=NO_CACHE)

        if path == LOGOUT and method == 'POST':
            sessions.pop(supplied, None)
            response = RedirectResponse(base + LOGIN, status_code=303, headers=NO_CACHE)
            response.delete_cookie(cookie, httponly=True, samesite='lax', secure=production or request.url.scheme == 'https')
            return response

        if production:
            request.state.production_console_authenticated = True
            if api_path == '/api/assets' or api_path.startswith('/api/assets/'):
                request.state.tenant_db_name = asset_database
        response = await call_next(request)
        if production:
            response.headers.update(NO_CACHE)
        return response
