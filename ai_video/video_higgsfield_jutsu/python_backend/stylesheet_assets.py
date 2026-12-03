"""Read shared design-sheet metadata and import selected original FTP images."""

from dataclasses import dataclass
from ftplib import FTP, FTP_TLS, all_errors
import logging
from pathlib import PurePosixPath
import re

from .video.errors import AssetError, MAX_IMAGE_BYTES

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
    directory: str
    enabled: bool


def stylesheet_scope(host):
    """Resolve a server-owned DB host to a fixed, allowed FTP root."""
    if not isinstance(host, str):
        raise StylesheetError('디자인시트에 등록된 host가 올바르지 않습니다.', 409)
    host = host.strip().lower().rstrip('.')
    if not re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?', host) or '..' in host:
        raise StylesheetError('디자인시트에 등록된 host가 올바르지 않습니다.', 409)
    directory = ('/home/chatty.kr/admin/ai/uploaded_files/stylesheet'
                 if host == 'admin.chatty.kr'
                 else f'/home/{host}/www/ai/uploaded_files/stylesheet')
    return StylesheetScope(host, directory, True)


class StylesheetCatalog:
    def __init__(self, config, assets, *, connect=None, ftp_factory=None):
        self.config, self.assets = config, assets
        self.connect, self.ftp_factory = connect, ftp_factory

    def _rows(self, *, ident=None, role=None, offset=0, limit=60):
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

    def list(self, *, role=None, offset=0, limit=60):
        if role is not None and role not in ROLE_TYPES:
            raise StylesheetError('배경·사물·캐릭터 중에서 유형을 선택하세요.')
        rows = self._rows(role=role, offset=offset, limit=limit + 1)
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

    def _download(self, scope, filename):
        # Never accept directory traversal or a client-selected remote path.
        if (not isinstance(filename, str) or not filename or len(filename) > 255
                or PurePosixPath(filename).name != filename or filename in ('.', '..')
                or '\\' in filename or any(ord(c) < 32 for c in filename)):
            raise StylesheetError('디자인시트 이미지 파일명이 올바르지 않습니다.')
        if PurePosixPath(filename).suffix.lower() not in ('.png', '.jpg', '.jpeg', '.webp', '.bmp'):
            raise StylesheetError('지원하지 않는 디자인시트 이미지 형식입니다.')
        if not all(self.config.get(k) for k in ('FTP_HOST', 'FTP_USER', 'FTP_PASSWORD')):
            raise StylesheetError('디자인시트 FTP 연결 설정이 필요합니다.', 503)
        use_tls = str(self.config.get('FTP_TLS', '')).lower() in ('1', 'true', 'yes')
        ftp = (self.ftp_factory or (FTP_TLS if use_tls else FTP))()
        stage = 'connect'
        try:
            ftp.connect(self.config['FTP_HOST'], int(self.config.get('FTP_PORT') or 21), timeout=8)
            stage = 'login'
            ftp.login(self.config['FTP_USER'], self.config['FTP_PASSWORD'])
            if use_tls:
                ftp.prot_p()
            stage = 'directory'
            ftp.cwd(scope.directory)
            stage = 'download'
            ftp.voidcmd('TYPE I')
            # Some FTP servers do not support SIZE; the streaming bound remains mandatory.
            try:
                size = ftp.size(filename)
            except all_errors:
                size = None
            if size is not None and not 0 < size <= MAX_IMAGE_BYTES:
                raise StylesheetError('디자인시트 이미지는 20MB 이하여야 합니다.')
            content = bytearray()

            def receive(block):
                if len(content) + len(block) > MAX_IMAGE_BYTES:
                    raise StylesheetError('디자인시트 이미지는 20MB 이하여야 합니다.')
                content.extend(block)

            ftp.retrbinary('RETR ' + filename, receive, blocksize=64 * 1024)
            if not content or (size is not None and len(content) != size):
                raise StylesheetError('디자인시트 이미지 전송이 완료되지 않았습니다.', 502)
            return bytes(content)
        except StylesheetError:
            raise
        except (*all_errors, ValueError) as error:
            logger.warning('[stylesheet] FTP 가져오기 실패 · host=%s · stage=%s · %s',
                           scope.host, stage, type(error).__name__)
            messages = {'login': '디자인시트 FTP 인증에 실패했습니다.',
                        'directory': '디자인시트 FTP 저장 경로에 접근할 수 없습니다.',
                        'download': '디자인시트 이미지 파일을 가져오지 못했습니다.'}
            raise StylesheetError(messages.get(stage, '디자인시트 FTP에 연결하지 못했습니다.'), 502) from None
        finally:
            ftp.close()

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
        content = self._download(scope, row['image_path'])
        # Reuse the same image validation and original-byte storage as local uploads.
        try:
            asset = self.assets.save(content, TYPE_ROLES[row['type']], row['image_path'],
                label=row['category_name'], appearance=(row['intro'] or '')[:1000])
        except AssetError as error:
            raise StylesheetError(str(error)) from None
        logger.info('[stylesheet] 에셋 적용 · host=%s · sheet=%s · role=%s · bytes=%s',
                    scope.host, ident, asset['role'], len(content))
        return {**asset, 'url': '/api/video/assets/' + asset['id'],
                'stylesheet': {'id': ident, 'host': scope.host,
                               'updatedAt': str(row['updated_at']) if row['updated_at'] else None}}

    def import_asset(self, ident):
        return self._import_row(self._selected_row(ident))

    def import_selection(self, selection):
        # Check every ID, scope and declared type before any original is downloaded.
        rows = [self._selected_row(entry['stylesheetid'], entry['type']) for entry in selection]
        return [self._import_row(row) for row in rows]
