"""Read shared design-sheet metadata and import selected original HTTPS images."""

from dataclasses import dataclass
import logging
from pathlib import PurePosixPath
import re
from time import monotonic
from urllib.parse import quote

import httpx

from ..video.errors import AssetError, MAX_IMAGE_BYTES

logger = logging.getLogger('uvicorn.error')
ROLE_TYPES = {'character': ('인물', '사람', '캐릭터', 'person', 'character'),
              'background': ('배경', 'background', 'environment'),
              'object': ('사물', 'object', 'prop', 'other')}
TYPE_ROLES = {kind: role for role, kinds in ROLE_TYPES.items() for kind in kinds}


def normalize_stylesheet_selection(body):
    """Normalize request entries, without losing type-to-sheet associations."""
    values = body.get('category', [])
    if not isinstance(values, list) or len(values) > 10:
        raise StylesheetError('category는 최대 10개 디자인시트의 배열이어야 합니다.')
    result, seen = [], set()
    for item in values:
        if not isinstance(item, dict):
            raise StylesheetError('category 항목은 type과 stylesheetid를 가진 객체여야 합니다.')
        kind = item.get('type')
        role = TYPE_ROLES.get(kind.strip().lower()) if isinstance(kind, str) else None
        if role is None:
            raise StylesheetError('디자인시트 type은 사람·인물·캐릭터, 배경, 사물 중에서 선택하세요.')
        ident = item.get('stylesheetid', item.get('stylesheetId'))
        if isinstance(ident, str) and re.fullmatch(r'[0-9]{1,19}', ident):
            ident = int(ident)
        if type(ident) is not int or not 0 < ident < 2**63:
            raise StylesheetError('stylesheetid는 양의 정수여야 합니다.')
        if 'stylesheetid' in item and 'stylesheetId' in item and str(item['stylesheetid']) != str(item['stylesheetId']):
            raise StylesheetError('stylesheetid와 stylesheetId가 서로 다릅니다.')
        if ident in seen:
            raise StylesheetError('같은 디자인시트를 중복 지정할 수 없습니다.')
        seen.add(ident)
        result.append({'type': role, 'stylesheetid': ident})
    return result


class StylesheetError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class StylesheetScope:
    host: str
    base_url: str
    enabled: bool


def stylesheet_scope(host):
    """Resolve the server-owned DB host to its HTTPS image directory."""
    if not isinstance(host, str):
        raise StylesheetError('디자인시트에 등록된 host가 올바르지 않습니다.', 409)
    host = host.strip().lower().rstrip('.')
    if not re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?', host) or '..' in host:
        raise StylesheetError('디자인시트에 등록된 host가 올바르지 않습니다.', 409)
    return StylesheetScope(host, f'https://{host}/ai/uploaded_files/stylesheet/', True)


class StylesheetCatalog:
    def __init__(self, config, assets, *, connect=None, http_transport=None):
        self.config, self.assets = config, assets
        self.connect, self.http_transport = connect, http_transport

    def _rows(self, *, ident=None, role=None, offset=0, limit=60, query=''):
        import pymysql
        keys = ('MARIA_DB_HOST', 'MARIA_DB_PORT', 'MARIA_DB_USER', 'MARIA_DB_PASSWORD')
        if not all(self.config.get(key) for key in keys):
            raise StylesheetError('디자인시트 DB 연결 설정이 필요합니다.', 503)
        connect = self.connect or pymysql.connect
        connection = None
        try:
            connection = connect(host=self.config['MARIA_DB_HOST'], port=int(self.config['MARIA_DB_PORT']),
                user=self.config['MARIA_DB_USER'], password=self.config['MARIA_DB_PASSWORD'],
                database='chatty', charset='utf8mb4', connect_timeout=5, read_timeout=8, write_timeout=5,
                cursorclass=pymysql.cursors.DictCursor)
            with connection.cursor() as cursor:
                cursor.execute('START TRANSACTION READ ONLY')
                # Shared sheets and the explicitly published administrator host
                # are available without a member context. Other member sheets
                # retain their existing scope; active/non-deleted is mandatory.
                where = "is_use='T' AND is_deleted='F' AND (user_id='0' OR host=%s)"
                params = ['admin.chatty.kr']
                if ident is not None:
                    where += ' AND id=%s'
                    params.append(ident)
                if role:
                    where += ' AND type IN (' + ','.join(['%s'] * len(ROLE_TYPES[role])) + ')'
                    params.extend(ROLE_TYPES[role])
                else:
                    kinds = tuple(TYPE_ROLES)
                    where += ' AND type IN (' + ','.join(['%s'] * len(kinds)) + ')'
                    params.extend(kinds)
                if query:
                    pattern = '%' + query.replace('!', '!!').replace('%', '!%').replace('_', '!_') + '%'
                    where += " AND (category_name LIKE %s ESCAPE '!' OR intro LIKE %s ESCAPE '!')"
                    params.extend((pattern, pattern))
                cursor.execute('SELECT id, host, category_name, intro, type, image_path, updated_at '
                    'FROM `chatty`.`stylesheet` WHERE ' + where + ' ORDER BY order_num, id LIMIT %s OFFSET %s',
                    (*params, limit, offset))
                return cursor.fetchall()
        except StylesheetError:
            raise
        except Exception as error:
            logger.warning('[stylesheet] DB 조회 실패 · %s', type(error).__name__)
            raise StylesheetError('디자인시트 목록을 조회하지 못했습니다. DB 연결을 확인하세요.', 503) from None
        finally:
            if connection is not None:
                try:
                    connection.rollback()
                finally:
                    connection.close()

    def list(self, *, role=None, offset=0, limit=60, query=''):
        if role is not None and role not in ROLE_TYPES:
            raise StylesheetError('배경·사물·캐릭터 중에서 유형을 선택하세요.')
        rows = self._rows(role=role, offset=offset, limit=limit + 1, query=query.strip())
        items = []
        for row in rows[:limit]:
            try:
                enabled = stylesheet_scope(row.get('host')).enabled
            except StylesheetError:
                enabled = False
            items.append({'id': row['id'], 'host': row.get('host'),
                          'role': TYPE_ROLES[row['type']], 'label': row['category_name'],
                          'description': row['intro'] or '', 'hasImage': bool(row['image_path']),
                          'enabled': enabled})
        return {'items': items, 'enabled': True,
                'nextOffset': offset + limit if len(rows) > limit else None}

    def _download(self, scope, filename, *, sheet_id=None):
        # Never accept directory traversal or a client-selected remote path.
        if (not isinstance(filename, str) or not filename or len(filename) > 255
                or PurePosixPath(filename).name != filename or filename in ('.', '..')
                or '\\' in filename or any(ord(c) < 32 for c in filename)):
            raise StylesheetError('디자인시트 이미지 파일명이 올바르지 않습니다.')
        if PurePosixPath(filename).suffix.lower() not in ('.png', '.jpg', '.jpeg', '.webp', '.bmp'):
            raise StylesheetError('지원하지 않는 디자인시트 이미지 형식입니다.')
        url = scope.base_url + quote(filename, safe='')
        # A third attempt is reserved for a TLS handshake timeout on the second attempt.
        attempt_limit = 2
        for attempt in (1, 2, 3):
            started = monotonic()
            connection = {'stage': 'connect', 'tcp_ms': None}

            def trace(event, _info):
                if event == 'connection.connect_tcp.complete':
                    connection['tcp_ms'] = round((monotonic() - started) * 1000)
                elif event == 'connection.start_tls.started':
                    connection['stage'] = 'tls_handshake'

            try:
                return self._download_once(scope, url, trace=trace)
            except (httpx.ConnectError, httpx.ConnectTimeout) as error:
                if (attempt == 2 and connection['stage'] == 'tls_handshake'
                        and isinstance(error, httpx.ConnectTimeout)):
                    attempt_limit = 3
                retrying = attempt < attempt_limit
                logger.warning(
                    '[stylesheet] HTTPS 연결 실패 · host=%s · sheet=%s · stage=%s · HTTP=None · %s'
                    ' · 경과=%sms · TCP 연결=%s · 연결 제한=10초 · 시도 %s/%s · %s',
                    scope.host, sheet_id if sheet_id is not None else '-', connection['stage'],
                    type(error).__name__, round((monotonic() - started) * 1000),
                    f"{connection['tcp_ms']}ms" if connection['tcp_ms'] is not None else '미확인',
                    attempt, attempt_limit, '재시도 예정' if retrying else '종료',
                )
                if not retrying:
                    raise StylesheetError('디자인시트 웹서버에서 이미지를 가져오지 못했습니다.', 502) from None

    def _download_once(self, scope, url, *, trace):
        stage, status = 'request', None
        try:
            # No FTP fallback, insecure TLS bypass, environment proxy credentials
            # or redirects to a different origin. Only the DB-owned image URL.
            with httpx.Client(timeout=httpx.Timeout(8, connect=10), follow_redirects=False, trust_env=False,
                              transport=self.http_transport) as client:
                with client.stream('GET', url, headers={'Accept-Encoding':'identity'},
                                   extensions={'trace': trace}) as response:
                    status = response.status_code
                    if status != 200:
                        detail = {403:'디자인시트 이미지 접근이 거부되었습니다.',
                                  404:'디자인시트 이미지 URL에 파일이 없습니다.'}.get(
                                      status, '디자인시트 웹서버가 정상 이미지를 반환하지 않았습니다.')
                        raise StylesheetError(f'{detail} (HTTP {status})', 502)
                    stage = 'download'
                    media_type = response.headers.get('Content-Type','').split(';',1)[0].strip().lower()
                    if media_type and not (media_type.startswith('image/') or media_type=='application/octet-stream'):
                        raise StylesheetError('디자인시트 웹서버가 이미지가 아닌 응답을 반환했습니다.', 502)
                    length = response.headers.get('Content-Length')
                    size = int(length) if length is not None else None
                    if size is not None and size > MAX_IMAGE_BYTES:
                        raise StylesheetError('디자인시트 이미지는 20MB 이하여야 합니다.')
                    content = bytearray()
                    for block in response.iter_bytes(chunk_size=64 * 1024):
                        if len(content) + len(block) > MAX_IMAGE_BYTES:
                            raise StylesheetError('디자인시트 이미지는 20MB 이하여야 합니다.')
                        content.extend(block)
                    encoded = response.headers.get('Content-Encoding','identity').lower()!='identity'
                    if not content or (size is not None and not encoded and len(content)!=size):
                        raise StylesheetError('디자인시트 이미지 전송이 완료되지 않았습니다.', 502)
                    return bytes(content)
        except StylesheetError:
            logger.warning('[stylesheet] HTTPS 가져오기 실패 · host=%s · stage=%s · HTTP=%s',
                           scope.host, stage, status)
            raise
        except (httpx.ConnectError, httpx.ConnectTimeout):
            raise
        except (httpx.HTTPError, ValueError) as error:
            logger.warning('[stylesheet] HTTPS 가져오기 실패 · host=%s · stage=%s · HTTP=%s · %s',
                           scope.host, stage, status, type(error).__name__)
            raise StylesheetError('디자인시트 웹서버에서 이미지를 가져오지 못했습니다.', 502) from None

    def _selected_row(self, ident, expected_role=None):
        if type(ident) is not int or ident <= 0:
            raise StylesheetError('유효한 디자인시트 ID를 선택하세요.')
        rows = self._rows(ident=ident, limit=1)
        if not rows:
            raise StylesheetError('사용 가능한 기본제공 디자인시트가 없습니다.', 404)
        row = rows[0]
        stylesheet_scope(row.get('host'))  # Validate the stored host before downloading anything.
        actual_role = TYPE_ROLES.get(row['type'])
        if actual_role is None or (expected_role is not None and actual_role != expected_role):
            raise StylesheetError('요청한 에셋 유형과 디자인시트에 등록된 유형이 다릅니다.', 409)
        if not row['image_path']:
            raise StylesheetError('이 디자인시트에는 이미지가 등록되지 않았습니다.', 409)
        return row

    def _import_row(self, row):
        scope = stylesheet_scope(row.get('host'))
        ident = row['id']
        source = {'id': ident, 'host': scope.host,
                  'url': scope.base_url + quote(row['image_path'], safe=''),
                  'updatedAt': str(row['updated_at']) if row['updated_at'] else None}
        # Reuse the same image validation and original-byte storage as local uploads.
        try:
            asset = self.assets.import_shared(
                source, lambda: self._download(scope, row['image_path'], sheet_id=ident), TYPE_ROLES[row['type']], row['image_path'],
                label=row['category_name'], appearance=(row['intro'] or '')[:1000])
        except AssetError as error:
            raise StylesheetError(str(error)) from None
        logger.info('[stylesheet] 에셋 적용 · host=%s · sheet=%s · role=%s',
                    scope.host, ident, asset['role'])
        return {**asset, 'url': '/api/video/assets/' + asset['id']}

    def import_asset(self, ident):
        return self._import_row(self._selected_row(ident))

    def import_selection(self, selection):
        # Check every ID, scope and declared type before any original is downloaded.
        rows = [self._selected_row(entry['stylesheetid'], entry['type']) for entry in selection]
        return [self._import_row(row) for row in rows]
