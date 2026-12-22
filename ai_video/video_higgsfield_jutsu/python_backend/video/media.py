"""Local media materialization, validation and upload endpoints."""

import asyncio
from contextlib import contextmanager
import hashlib
from io import BytesIO
import ipaddress
import json
import logging
import math
import os
from pathlib import Path
import re
import socket
import time
from threading import RLock
from urllib.parse import urlparse
from uuid import uuid4

import httpcore
import httpx
from PIL import Image, UnidentifiedImageError
from mutagen import MutagenError
from mutagen.mp3 import MP3
from mutagen.wave import WAVE
from fastapi import (
    APIRouter,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
)
from fastapi.responses import FileResponse
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.formparsers import MultiPartException

from .errors import (
    ASSET_ID,
    AUDIO_MEDIA_TYPES,
    AssetError,
    MAX_AUDIO_BYTES,
    MAX_AUDIO_CLIPS,
    MAX_FORM_OVERHEAD,
    MAX_IMAGE_BYTES,
    MAX_REFERENCE_BYTES,
    ROLES,
    UUID,
    TemporaryVideoDnsError,
    VideoError,
)

class PublicNetworkBackend(httpcore.AsyncNetworkBackend):
    """Connect to the validated IP; HTTPcore retains the original TLS SNI name."""

    def __init__(self):
        self.backend = httpcore.AnyIOBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        addresses = await _public_addresses(host,port)
        return await self.backend.connect_tcp(
            addresses[0][4][0],
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )

    async def connect_unix_socket(self, *args, **kwargs):
        raise VideoError("로컬 소켓 연결은 허용하지 않습니다.")

    async def sleep(self, seconds):
        await asyncio.sleep(seconds)



class PublicHTTPTransport(httpx.AsyncHTTPTransport):
    def __init__(self):
        super().__init__(retries=0)
        # HTTPX does not expose HTTPcore's backend in its public constructor.
        # Keep HTTPX's TLS/stream/error handling and replace only DNS+TCP creation.
        self._pool._network_backend = PublicNetworkBackend()



async def _public_addresses(host,port):
    try:
        addresses=await asyncio.to_thread(socket.getaddrinfo,host,port,type=socket.SOCK_STREAM)
    except OSError as error:
        failure = TemporaryVideoDnsError if error.errno == socket.EAI_AGAIN else VideoError
        raise failure(f'영상 저장소 DNS 조회 실패 · host={host} · errno={error.errno}', status_code=503) from None
    if not addresses:
        raise VideoError(f'영상 저장소 DNS 응답이 비어 있습니다 · host={host}',status_code=503)
    try:
        public=all(ipaddress.ip_address(row[4][0]).is_global for row in addresses)
    except ValueError:
        public=False
    if not public:
        raise VideoError(f'공개 IP가 아닌 영상 저장소 연결을 차단했습니다 · host={host}',status_code=400)
    return addresses


async def public_https(url):
    try:
        if not isinstance(url,str) or any(ord(ch)<32 or ord(ch)==127 for ch in url):
            raise ValueError()
        parsed = urlparse(url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.port not in (None, 443)
        ):
            raise ValueError()
    except (ValueError,TypeError):
        raise VideoError('영상 주소 형식 오류: HTTPS·443 포트·인증정보 없는 주소가 필요합니다.',status_code=400) from None
    await _public_addresses(parsed.hostname,443)
    return parsed



def inspect_video(path, *, max_duration=None, min_fps=0, check_dimensions=False):
    try:
        import cv2
    except ImportError:
        raise VideoError(
            "영상 검증에 필요한 기존 opencv-python-headless 의존성을 설치하세요."
        ) from None
    capture = cv2.VideoCapture(str(path))
    try:
        if not capture.isOpened():
            raise VideoError("프리비즈 MP4를 읽을 수 없습니다.")
        fps = capture.get(cv2.CAP_PROP_FPS)
        count = capture.get(cv2.CAP_PROP_FRAME_COUNT)
        width = capture.get(cv2.CAP_PROP_FRAME_WIDTH)
        height = capture.get(cv2.CAP_PROP_FRAME_HEIGHT)
        if not all(math.isfinite(x) and x > 0 for x in (fps, count, width, height)):
            raise VideoError("영상 길이·해상도 정보를 확인할 수 없습니다.")
        duration = count / fps
        if fps < min_fps or (
            check_dimensions
            and (
                not (240 <= width <= 4096 and 240 <= height <= 4096)
                or max(width / height, height / width) > 8
            )
        ):
            fps_requirement = f"{min_fps}fps 이상, " if min_fps else ""
            raise VideoError(
                f"참고 MP4는 {fps_requirement}가로·세로 240~4096px, 화면 비율 8:1 이내여야 합니다. (현재 {fps:.2f}fps, {int(width)}×{int(height)})"
            )
        if max_duration is not None and not 1 <= duration <= max_duration:
            raise VideoError(f"참고 영상 길이는 1~{max_duration}초여야 합니다.")
        return {"duration": duration, "fps": fps, "width": int(width), "height": int(height)}
    finally:
        capture.release()



class VideoAssets:
    _lifecycle_lock = RLock()

    def __init__(self, root, *, storage_subdir="runtime/data/wan-assets", max_images=10):
        self.root = Path(root) / storage_subdir
        self.max_images = max_images

    @contextmanager
    def shared_lock(self):
        """Serialize shared imports, touches and eviction across local workers."""
        with self._lifecycle_lock:
            self.root.mkdir(parents=True, exist_ok=True)
            path = self.root / '.shared-assets.lock'
            if self.root.is_symlink() or path.is_symlink():
                raise AssetError('에셋 저장소 링크는 사용할 수 없습니다.')
            with path.open('a+b') as handle:
                if path.stat().st_size == 0:
                    handle.write(b'0'); handle.flush()
                deadline = time.monotonic() + 30
                while True:
                    try:
                        handle.seek(0)
                        if os.name == 'nt':
                            import msvcrt
                            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                        else:
                            import fcntl
                            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise TimeoutError('공용 에셋 파일 잠금 대기 초과') from None
                        time.sleep(.05)
                try:
                    yield
                finally:
                    handle.seek(0)
                    if os.name == 'nt':
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _save_metadata(self, data):
        path = self.root / (data['id'] + '.json')
        temporary = path.with_suffix('.' + uuid4().hex + '.tmp')
        try:
            temporary.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
            for attempt in range(4):
                try:
                    temporary.replace(path)
                    break
                except PermissionError:
                    if attempt == 3: raise
                    time.sleep(.02 * 2**attempt)
        finally:
            temporary.unlink(missing_ok=True)

    def import_shared(self, source, download, role, name, *, label=None, appearance=None):
        with self.shared_lock():
            expired = None
            for path in self.root.glob('*.json'):
                if path.is_symlink(): continue
                try:
                    data = json.loads(path.read_text(encoding='utf-8'))
                    if not isinstance(data, dict): continue
                    if data.get('sourceKind') != 'shared_stylesheet' or data.get('stylesheet') != source:
                        continue
                    if path.stem != data.get('id'): continue
                    try:
                        data, binary = self._get(data['id'])
                    except FileNotFoundError:
                        if (ASSET_ID.fullmatch(data.get('id', '')) and data.get('role') == role
                                and data.get('extension') in ('.jpg', '.png', '.webp', '.bmp')):
                            expired = data
                        continue
                    if data['role'] != role or hashlib.sha256(binary.read_bytes()).hexdigest() != data.get('sha256'):
                        continue
                except (OSError, ValueError, KeyError):
                    continue
                data['lastUsedAt'] = time.time()
                self._save_metadata(data)
                return data
            content = download()
            digest = hashlib.sha256(content).hexdigest()
            if expired and expired.get('sha256') == digest:
                target = self.root / (expired['id'] + expired['extension'])
                if target.is_symlink(): raise AssetError('에셋 링크 파일은 사용할 수 없습니다.')
                target.write_bytes(content)
                expired.pop('cacheExpiredAt', None)
                expired['lastUsedAt'] = time.time()
                self._save_metadata(expired)
                return expired
            data = self.save(content, role, name, label=label, appearance=appearance)
            data.update(sourceKind='shared_stylesheet', stylesheet=source,
                        sha256=digest,
                        downloadedAt=time.time(), lastUsedAt=time.time())
            self._save_metadata(data)
            return data

    def cleanup_shared(self, active_ids, *, now=None):
        """Evict only explicitly registered shared bytes; retain provenance JSON."""
        with self.shared_lock():
            protected = set(active_ids())  # Fail closed if the job store cannot be read.
            current = time.time() if now is None else now
            removed = size = 0
            for path in self.root.glob('*.json'):
                if path.is_symlink(): continue
                try:
                    data = json.loads(path.read_text(encoding='utf-8'))
                    if not isinstance(data, dict): continue
                    if data.get('sourceKind') != 'shared_stylesheet' or data.get('id') in protected:
                        continue
                    last = data.get('lastUsedAt')
                    if not isinstance(last, (int, float)) or not math.isfinite(last) or last > current - 7 * 86400:
                        continue
                    data, binary = self._get(data['id'])
                    count = binary.stat().st_size
                    binary.unlink()
                    data['cacheExpiredAt'] = current
                    self._save_metadata(data)
                    removed += 1; size += count
                except (FileNotFoundError, ValueError, KeyError):
                    continue
            return {'filesDeleted': removed, 'bytesDeleted': size}

    def save(self, content, role, name, *, source_object_id=None, label=None, appearance=None, purpose=None,
             background_coverage=None):
        from ..assets.asset_roles import canonical_asset_role
        from ..assets.character_provenance import PHOTO_REFERENCE_CHARACTER_ID, photo_reference_character_id
        role=canonical_asset_role(role)
        if purpose not in (None, '', 'wear') or purpose == 'wear' and role != 'object':
            raise AssetError('착용 용도는 사물 에셋에만 지정할 수 있습니다.')
        extras = {'purpose': purpose} if purpose else {}
        if background_coverage is not None:
            if role != 'background' or background_coverage not in ('full', 'partial'):
                raise AssetError('배경 범위는 배경 에셋에만 full 또는 partial로 지정할 수 있습니다.')
            extras['backgroundCoverage'] = background_coverage
        for key, value, limit in (('sourceObjectId', source_object_id, 256),
                                  ('label', label, 120), ('appearance', appearance, 1000)):
            if value is None or value == '':
                continue
            if not isinstance(value, str) or not value.strip() or len(value) > limit or any(ord(c) < 32 for c in value):
                raise AssetError('에셋 연결 정보가 올바르지 않습니다.')
            extras[key] = value.strip()
        if role == "audio":
            if extras:
                raise AssetError('음원에는 객체 연결 정보를 지정할 수 없습니다.')
            return self.save_audio(content, name)
        if role not in ROLES:
            raise AssetError("에셋 유형은 배경, 캐릭터, 사물, 음원 중에서 선택하세요.")
        if not content or len(content) > MAX_IMAGE_BYTES:
            raise AssetError("이미지 파일은 20MB 이하여야 합니다.")
        try:
            with Image.open(BytesIO(content)) as original:
                width, height = original.size
                if original.format not in ("JPEG", "PNG", "WEBP", "BMP"):
                    raise AssetError("JPG, PNG, WEBP, BMP 이미지를 사용하세요.")
                if (
                    not (240 <= width <= 8000 and 240 <= height <= 8000)
                    or max(width / height, height / width) > 8
                ):
                    raise AssetError(
                        "에셋 이미지는 가로·세로 240~8000px, 화면 비율 8:1 이내여야 합니다."
                    )
                image_format = original.format
                original.verify()
                if image_format == "PNG" and (character_id := photo_reference_character_id(original.info)):
                    extras[PHOTO_REFERENCE_CHARACTER_ID] = character_id
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
            raise AssetError("유효한 이미지 파일을 읽을 수 없습니다.") from None
        extension = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "BMP": ".bmp"}[image_format]
        return self.write_asset(content, role, name, extension, Image.MIME[image_format],
                                width=width, height=height,
                                **({'characterLayout':'single'} if role=='character' else {}), **extras)

    def save_audio(self, content, name):
        extension = Path(name or "").suffix.lower()
        if extension not in AUDIO_MEDIA_TYPES:
            raise AssetError("MP3 또는 WAV 음원을 사용하세요.")
        if not 0 < len(content) <= MAX_AUDIO_BYTES:
            raise AssetError("음원 파일은 각각 10MB 이하여야 합니다.")
        try:
            reader = MP3 if extension == ".mp3" else WAVE
            duration = reader(BytesIO(content)).info.length
        except (MutagenError, ValueError, OSError):
            raise AssetError("유효한 음원 파일을 읽을 수 없습니다.") from None
        return self.write_asset(content, "audio", name, extension, AUDIO_MEDIA_TYPES[extension],
                                duration=duration)

    def write_asset(self, content, role, name, extension, media_type, **details):
        asset_id = str(uuid4())
        self.root.mkdir(parents=True, exist_ok=True)
        filename = str(name or "reference").replace("\\", "/").rsplit("/", 1)[-1][:120]
        metadata = {
            "id": asset_id,
            "role": role,
            "name": filename,
            **details,
            "mediaType": media_type,
            "extension": extension,
            "originalBytes": True,
        }
        (self.root / (asset_id + extension)).write_bytes(content)
        (self.root / (asset_id + ".json")).write_text(
            json.dumps(metadata, ensure_ascii=False), encoding="utf-8"
        )
        return metadata

    def get(self, asset_id):
        with self.shared_lock():
            data, path = self._get(asset_id)
            if data.get('sourceKind') == 'shared_stylesheet':
                data['lastUsedAt'] = time.time()
                self._save_metadata(data)
            return data, path

    def _get(self, asset_id):
        if not isinstance(asset_id, str) or not ASSET_ID.fullmatch(asset_id):
            raise AssetError("에셋 식별자가 올바르지 않습니다.")
        metadata = self.root / (asset_id + ".json")
        if not metadata.is_file() or metadata.is_symlink():
            raise FileNotFoundError("선택한 에셋을 찾을 수 없습니다.")
        try:
            data = json.loads(metadata.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise AssetError("에셋 정보를 읽을 수 없습니다.") from None
        from ..assets.asset_roles import canonical_asset_role
        role = canonical_asset_role(data.get("role"))
        data['role']=role
        if role=='character':
            data['characterLayout']='single'
        if data.get("id") != asset_id or (role not in ROLES and role != "audio"):
            raise AssetError("에셋 정보가 올바르지 않습니다.")
        extension = data.get("extension", ".jpg")
        allowed_extensions = AUDIO_MEDIA_TYPES if role == "audio" else (".jpg", ".png", ".webp", ".bmp")
        if extension not in allowed_extensions:
            raise AssetError("에셋 파일 형식이 올바르지 않습니다.")
        path = self.root / (asset_id + extension)
        if not path.is_file() or path.is_symlink():
            raise FileNotFoundError("선택한 에셋을 찾을 수 없습니다.")
        if extension == ".png":
            from ..assets.character_provenance import PHOTO_REFERENCE_CHARACTER_ID, photo_reference_character_id

            # Older imports can have the original PNG marker without a matching sidecar field.
            if not photo_reference_character_id(data):
                try:
                    with Image.open(path) as image:
                        if image.format == "PNG" and (character_id := photo_reference_character_id(image.info)):
                            data[PHOTO_REFERENCE_CHARACTER_ID] = character_id
                except (OSError, Image.DecompressionBombError):
                    raise AssetError("에셋 이미지의 정보를 읽을 수 없습니다.") from None
        return data, path

    def resolve(self, asset_ids):
        if not isinstance(asset_ids, list) or len(asset_ids) > self.max_images + MAX_AUDIO_CLIPS:
            raise AssetError(f"참고 이미지는 {self.max_images}개, 음원은 {MAX_AUDIO_CLIPS}개까지 추가할 수 있습니다.")
        if any(
            not isinstance(value, str) or not ASSET_ID.fullmatch(value) for value in asset_ids
        ) or len(set(asset_ids)) != len(asset_ids):
            raise AssetError("에셋 식별자가 올바르지 않거나 중복되었습니다.")
        # Usage bookkeeping must not change idempotent job options on every retry.
        assets = [{key: value for key, value in self.get(asset_id)[0].items()
                   if key not in {'lastUsedAt', 'cacheExpiredAt'}} for asset_id in asset_ids]
        audio = [asset for asset in assets if asset["role"] == "audio"]
        if len(assets) - len(audio) > self.max_images:
            raise AssetError(f"참고 이미지는 총 {self.max_images}개까지 추가할 수 있습니다.")
        if len(audio) > MAX_AUDIO_CLIPS:
            raise AssetError(f"참고 음원은 최대 {MAX_AUDIO_CLIPS}개까지 추가할 수 있습니다.")
        return assets



class LimitedUploadRoute(APIRoute):
    """Bound the request before FastAPI spools multipart UploadFile objects."""

    upload_limits = {
        "/assets": (MAX_IMAGE_BYTES, "에셋 업로드 요청이 20MB 제한을 초과합니다."),
        "/previs": (MAX_REFERENCE_BYTES, "프리비즈 업로드 요청이 100MB 제한을 초과합니다."),
    }

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def limited(request):
            limit_config = self.upload_limits.get("/" + request.url.path.rsplit("/", 1)[-1])
            if request.method != "POST" or limit_config is None:
                return await handler(request)
            file_limit, message = limit_config
            limit = file_limit + MAX_FORM_OVERHEAD
            length = request.headers.get("content-length")
            if length is not None and (not length.isdigit() or int(length) > limit):
                raise HTTPException(413, detail=message)
            size, exceeded = 0, False

            async def receive():
                nonlocal size, exceeded
                message = await request.receive()
                size += len(message.get("body", b""))
                if size > limit:
                    exceeded = True
                    # Starlette closes in-progress spooled files for this error.
                    raise MultiPartException(message)
                return message

            try:
                return await handler(Request(request.scope, receive=receive))
            except StarletteHTTPException:
                if exceeded:
                    raise HTTPException(413, detail=message) from None
                raise

        return limited



class UploadedPrevis:
    def __init__(
        self, root, archive, *, storage_subdir="runtime/wan-inputs", api_prefix="/api/wan"
    ):
        self.directory = Path(root).resolve() / storage_subdir
        self.storage_subdir = storage_subdir
        self.api_prefix = api_prefix
        self.archive = archive

    def get(self, source_id):
        if not isinstance(source_id, str) or not re.fullmatch(UUID, source_id):
            raise VideoError("업로드한 프리비즈 식별자가 올바르지 않습니다.")
        folder = self.directory / source_id
        record = folder / "source.json"
        if folder.is_symlink() or record.is_symlink():
            raise VideoError("업로드한 프리비즈 경로가 올바르지 않습니다.")
        path = self.archive.path("uploaded-" + source_id)
        try:
            data = json.loads(record.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise FileNotFoundError("업로드한 프리비즈 정보를 찾을 수 없습니다.") from None
        if data.get("id") != source_id or path != folder / "previs.mp4":
            raise VideoError("업로드한 프리비즈 정보가 일치하지 않습니다.")
        asset = self.archive.record("uploaded-" + source_id)
        return {
            **data,
            "source": {"uploadedId": source_id},
            "videoUrl": self.api_prefix + "/previs/" + source_id + "/video",
            "expiresAt": asset["expiresAt"],
        }, path

    async def save(self, file, scene_prompt=""):
        name = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1][:200]
        if not name.lower().endswith(".mp4"):
            raise VideoError("프리비즈는 MP4 파일로 등록하세요.")
        if len(scene_prompt) > 8000:
            raise VideoError("장면 설명은 8000자 이하여야 합니다.")
        source_id = str(uuid4())
        folder = self.directory / source_id
        # safe_path also rejects symlink ancestors before creating any files.
        target = self.archive.safe_path(Path(self.storage_subdir) / source_id / "previs.mp4")
        folder.mkdir(parents=True, exist_ok=False)
        partial = folder / "previs.part"
        record = folder / "source.json"
        published = False
        try:
            size = 0
            with partial.open("xb") as output:
                while chunk := await file.read(1024 * 1024):
                    if size == 0 and chunk[4:8] != b"ftyp":
                        raise VideoError("올바른 MP4 파일이 아닙니다.")
                    size += len(chunk)
                    if size > MAX_REFERENCE_BYTES:
                        raise VideoError("프리비즈 MP4는 100MB 이하여야 합니다.", status_code=413)
                    output.write(chunk)
            if not size:
                raise VideoError("빈 MP4 파일은 등록할 수 없습니다.")
            try:
                metadata = await asyncio.to_thread(
                    inspect_video, partial, max_duration=None, min_fps=0, check_dimensions=False
                )
            except VideoError as error:
                metadata = {
                    "duration": None,
                    "fps": None,
                    "width": None,
                    "height": None,
                    "inspectionWarning": str(error),
                }
            data = {
                "id": source_id,
                "name": name,
                "metadata": metadata,
                "size": size,
                "scenePrompt": scene_prompt.strip(),
            }
            record.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            partial.replace(target)
            self.archive.track("uploaded-" + source_id, target)
            result, _ = self.get(source_id)
            published = True
            return result
        finally:
            partial.unlink(missing_ok=True)
            if not published:
                target.unlink(missing_ok=True)
                record.unlink(missing_ok=True)
                folder.rmdir()

    def recent(self):
        from ..storage.media_archive import MediaExpired

        records = sorted(
            self.directory.glob("*/source.json"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        result = []
        for record in records:
            if not re.fullmatch(UUID, record.parent.name):
                continue
            try:
                result.append(self.get(record.parent.name)[0])
            except (MediaExpired, FileNotFoundError, VideoError):
                continue
            if len(result) >= 30:
                break
        return result



def create_previs_upload_router(previs, *, api_prefix=None):
    from ..storage.media_archive import MediaExpired

    api_prefix = previs.api_prefix if api_prefix is None else api_prefix
    router = APIRouter(route_class=LimitedUploadRoute)

    @router.post(api_prefix + "/previs", status_code=201)
    async def upload_previs(
        file: UploadFile = File(...), scene_prompt: str = Form("", alias="scenePrompt")
    ):
        try:
            return await previs.save(file, scene_prompt)
        except VideoError as error:
            raise HTTPException(error.status_code or 400, detail=str(error)) from None
        finally:
            await file.close()

    @router.get(api_prefix + "/previs")
    async def list_previs():
        return {"sources": await asyncio.to_thread(previs.recent)}

    @router.get(api_prefix + "/previs/{source_id}/video")
    async def preview_previs(source_id: str):
        try:
            _, path = previs.get(source_id)
        except MediaExpired as error:
            raise HTTPException(410, detail=str(error)) from None
        except FileNotFoundError:
            raise HTTPException(404, detail="등록된 프리비즈 파일이 없습니다.") from None
        except VideoError as error:
            raise HTTPException(400, detail=str(error)) from None
        return FileResponse(
            path,
            media_type="video/mp4",
            headers={"cache-control": "no-store", "x-content-type-options": "nosniff"},
        )

    return router



async def download_video(
    url, target, *, headers=None, max_bytes=MAX_REFERENCE_BYTES, transport=None
):
    try:
        await public_https(url)
    except TemporaryVideoDnsError:
        raise
    except VideoError as error:
        try:
            parsed=urlparse(url)
            scheme=re.sub(r'[^a-zA-Z0-9+-]','?',parsed.scheme)[:20]
            host=re.sub(r'[^a-zA-Z0-9.:-]','?',parsed.hostname or '')[:253]
        except (ValueError,TypeError,AttributeError):
            scheme,host='invalid','invalid'
        logging.getLogger('uvicorn.error').warning(
            '[video-download] 결과 주소 검증 실패 · scheme=%s host=%s status=%s · %s',
            scheme,host,error.status_code,str(error))
        raise
    partial = Path(str(target) + ".part")
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(90, connect=15),
            follow_redirects=False,
            trust_env=False,
            transport=transport or PublicHTTPTransport(),
        ) as http:
            async with http.stream("GET", url, headers=headers or {}) as response:
                if not response.is_success:
                    raise VideoError(
                        f"영상 다운로드 실패 또는 링크 만료 (HTTP {response.status_code}).",
                        status_code=response.status_code,
                    )
                length = response.headers.get("content-length")
                if length and max_bytes is not None and int(length) > max_bytes:
                    raise VideoError("영상 파일 크기 제한을 초과했습니다.")
                size = 0
                with partial.open("wb") as output:
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if max_bytes is not None and size > max_bytes:
                            raise VideoError("영상 파일 크기 제한을 초과했습니다.")
                        output.write(chunk)
        with partial.open("rb") as content:
            if b"ftyp" not in content.read(32):
                raise VideoError("다운로드한 결과가 MP4 파일이 아닙니다.")
        partial.replace(target)
    except httpx.RequestError:
        raise VideoError("영상 파일 다운로드 연결에 실패했습니다.") from None
    finally:
        partial.unlink(missing_ok=True)
