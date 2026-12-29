"""Publish job media to the tenant upload directory."""

from hashlib import file_digest, sha256
from io import BytesIO
import logging
import os
from pathlib import Path
import re
from stat import S_ISREG
from shutil import copyfileobj
from tempfile import NamedTemporaryFile
from uuid import UUID

from PIL import Image, ImageDraw

from ..storage.video_paths import VideoJobPaths
from ..storage.media_archive import ArchiveError
from .usage_database import usage_database_allowed

logger = logging.getLogger('uvicorn.error')
UPLOAD_DOMAIN_BY_DATABASE = {'dev_user': 'php8.han.kr', 'testchatbot1': 'test.han.kr'}
PNG_SIGNATURE = bytes.fromhex('89504e470d0a1a0a')


def _upload_path(config, relative_dir):
    if relative_dir.is_absolute() or '..' in relative_dir.parts:
        raise ValueError('허용된 업로드 상대 경로가 아닙니다.')
    root = Path(config.get('VIDEO_LOG_IMAGE_WEB_ROOT') or '/FileUpload').resolve()
    destination = root / relative_dir
    if destination.resolve() != destination or destination.is_symlink():
        raise ValueError('허용된 저장 폴더와 실제 경로가 다릅니다.')
    return destination


def _chatbot_upload_dir(db_name, chatbot_id):
    if not usage_database_allowed(db_name, override=True):
        raise ValueError('올바른 db_name을 입력하세요.')
    try:
        chatbot_uuid = str(UUID(chatbot_id))
    except (AttributeError, TypeError, ValueError):
        raise ValueError('chatbotid에 올바른 UUID를 입력하세요.') from None
    domain = UPLOAD_DOMAIN_BY_DATABASE.get(db_name.lower(), f'{db_name}.han.kr')
    return Path(domain) / chatbot_uuid.rsplit('-', 1)[1]


def published_job_files(config, db_name, chatbot_id, job_id):
    # Resolve only the tenant and names assigned by the publishing code.
    if str(UUID(job_id)) != job_id:
        raise ValueError('작업 ID가 올바른 UUID 형식이 아닙니다.')
    tenant = _chatbot_upload_dir(db_name, chatbot_id)
    videos = tenant / 'previs-video'
    guides = tenant / 'guide-images'
    guide_pattern = re.compile(r'guide-' + re.escape(job_id) + r'-[0-9]+\.png')
    candidates = [videos / f'video-{job_id}.mp4', videos / f'{job_id}.mp4',
                  videos / video_preview_name(job_id)]
    try:
        candidates.extend(guides / path.name for path in _upload_path(config, guides).iterdir()
                          if guide_pattern.fullmatch(path.name))
    except FileNotFoundError:
        pass
    for relative in candidates:
        path = _upload_path(config, relative)
        try:
            mode = path.stat().st_mode
        except FileNotFoundError:
            continue
        if not S_ISREG(mode):
            raise ValueError('게시된 작업 파일이 일반 파일이 아닙니다.')
        yield relative, path


def _upload_public_url(relative_path):
    domain, *upload_parts = relative_path.parts
    return f"https://{domain}/study/uploaded_files/{'/'.join(upload_parts)}"


def _create_upload_directory(destination):
    try:
        destination.mkdir(mode=0o755)
        return True
    except FileExistsError:
        if not destination.is_dir() or destination.is_symlink():
            raise ValueError('업로드 경로에 폴더가 아닌 항목이 있습니다.') from None
        return False


def _write_upload(target, write):
    if target.exists():
        return False
    temp_path = None
    try:
        with NamedTemporaryFile(dir=target.parent, suffix='.tmp', delete=False) as temp:
            temp_path = Path(temp.name)
            write(temp)
        temp_path.chmod(0o644)
        try:
            os.link(temp_path, target)
        except FileExistsError:
            return False
        return True
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def _store_png(target, content):
    written = _write_upload(target, lambda file: file.write(content))
    if target.is_symlink() or not target.is_file() or target.read_bytes() != content:
        raise ValueError('저장 파일이 원본 이미지와 일치하지 않습니다.')
    return written


def log_upload_skipped(job_id, label, reason):
    logger.info('[FileUpload] %s 저장 생략 · job=%s · 사유=%s', label, job_id, reason)


def _log_upload_saved(job_id, label, target, written, *, log_existing=True):
    if written or log_existing:
        logger.info('[FileUpload] %s %s · job=%s · 파일=%s',
                    label, '저장 완료' if written else '기존 파일 확인', job_id, target)


def design_asset_upload_path(config, db_name, chatbot_id, job_id):
    if str(UUID(job_id)) != job_id:
        raise ValueError('작업 ID가 올바른 UUID 형식이 아닙니다.')
    relative = _chatbot_upload_dir(db_name, chatbot_id) / 'design-asset' / f'asset-{job_id}.png'
    return _upload_path(config, relative), _upload_public_url(relative)


def publish_design_asset_png(config, db_name, chatbot_id, job_id, source):
    if config.get('PREVIS_STORAGE_MODE') != 'server' or config.get('PREVIS_HANDOFF_EXPORT') == '1':
        return ''
    try:
        target, url = design_asset_upload_path(config, db_name, chatbot_id, job_id)
        if not target.parent.parent.is_dir():
            raise FileNotFoundError('chatbotid의 상위 폴더 또는 운영 컨테이너 마운트를 확인하세요.')
        content = source.read_bytes()
        if not content.startswith(PNG_SIGNATURE):
            raise ValueError('원본 파일이 PNG가 아닙니다.')
        _create_upload_directory(target.parent)
        written = _store_png(target, content)
        _log_upload_saved(job_id, '디자인 에셋', target, written)
        return url
    except (OSError, ValueError) as error:
        logger.warning('[FileUpload] 디자인 에셋 저장 실패 · job=%s · %s · %s',
                       job_id, type(error).__name__, getattr(error, 'strerror', None) or str(error))
        return ''


def save_guide_image_sample(config, db_name, chatbot_id):
    relative_dir = _chatbot_upload_dir(db_name, chatbot_id) / 'guide-images'
    destination = _upload_path(config, relative_dir)
    created = _create_upload_directory(destination)
    image = Image.new('RGB', (320, 180), '#d9e6ee')
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 112, 319, 179), fill='#afb9a8')
    draw.rectangle((111, 96, 209, 130), fill='#a57759')
    for x, color in ((75, '#2e7095'), (245, '#af6170')):
        draw.ellipse((x - 9, 57, x + 9, 75), fill=color)
        draw.line((x, 78, x, 114), fill=color, width=9)
        draw.line((x - 12, 136, x, 112, x + 12, 136), fill=color, width=6)
    content = BytesIO()
    image.save(content, format='PNG')
    target = destination / 'guide-sample.png'
    _store_png(target, content.getvalue())
    path = _upload_public_url(relative_dir)
    return {'created': created, 'path': path, 'samplePath': f'{path}/{target.name}'}


def _publish_guide(archive, config, db_name, chatbot_id, job_id, guide, *, log_existing=True):
    if config.get('PREVIS_STORAGE_MODE') != 'server' or config.get('PREVIS_HANDOFF_EXPORT') == '1':
        return ''
    if archive is None:
        log_upload_skipped(job_id, '공간 가이드', '저장소 미설정')
        return ''
    stage = '저장 폴더 확인'
    destination_dir = Path(config.get('VIDEO_LOG_IMAGE_WEB_ROOT') or '/FileUpload')
    try:
        if str(UUID(job_id)) != job_id:
            raise ValueError('작업 ID가 올바른 UUID 형식이 아닙니다.')
        relative_dir = _chatbot_upload_dir(db_name, chatbot_id) / 'guide-images'
        destination_dir = _upload_path(config, relative_dir)
        if not destination_dir.parent.is_dir():
            raise FileNotFoundError('chatbotid의 상위 폴더 또는 운영 컨테이너 마운트를 확인하세요.')

        stage = '원본 PNG 확인'
        source = archive.safe_path((VideoJobPaths(archive.root, job_id).guides / guide['name']).relative_to(archive.root))
        content = source.read_bytes()
        digest = sha256(content).hexdigest()
        if not content.startswith(PNG_SIGNATURE) or digest != guide.get('sha256'):
            raise ValueError('spatial guide PNG or checksum invalid')

        stage = '저장 폴더 생성'
        _create_upload_directory(destination_dir)
        stage = '이미지 파일 쓰기'
        target = destination_dir / f'guide-{job_id}-{guide["index"]}.png'
        written = _store_png(target, content)
        _log_upload_saved(job_id, '공간 가이드', target, written, log_existing=log_existing)
        return _upload_public_url(relative_dir / target.name)
    except (OSError, ValueError, ArchiveError) as error:
        logger.warning(
            '[FileUpload] 공간 가이드 저장 실패 · job=%s · 단계=%s · 폴더=%s · %s · %s',
            job_id, stage, destination_dir, type(error).__name__, getattr(error, 'strerror', None) or str(error),
        )
        return ''


def video_preview_name(job_id):
    return f'preview-{job_id}.mp4'


def completed_video_url(archive, config, db_name, chatbot_id, job_id):
    if config.get('PREVIS_STORAGE_MODE') != 'server' or config.get('PREVIS_HANDOFF_EXPORT') == '1':
        return ''
    if archive is None:
        log_upload_skipped(job_id, '최종 영상', '저장소 미설정')
        return ''
    stage = '원본 MP4 확인'
    destination = Path(config.get('VIDEO_LOG_IMAGE_WEB_ROOT') or '/FileUpload')
    try:
        if str(UUID(job_id)) != job_id:
            raise ValueError('작업 ID가 올바른 UUID 형식이 아닙니다.')
        source = archive.safe_path(VideoJobPaths(archive.root, job_id).result.relative_to(archive.root))
        if not source.is_file() or source.stat().st_size == 0:
            raise FileNotFoundError('완료된 원본 MP4가 없거나 비어 있습니다.')
        stage = '저장 폴더 확인'
        relative_dir = _chatbot_upload_dir(db_name, chatbot_id) / 'previs-video'
        destination = _upload_path(config, relative_dir)
        if not destination.parent.is_dir():
            raise FileNotFoundError('chatbotid의 상위 폴더 또는 운영 컨테이너 마운트를 확인하세요.')
        _create_upload_directory(destination)
        stage = '영상 파일 쓰기 및 무결성 확인'
        target = destination / f'video-{job_id}.mp4'
        with source.open('rb') as stream:
            written = _write_upload(target, lambda file: copyfileobj(stream, file, length=1024 * 1024))
            if target.is_symlink() or not target.is_file() or target.stat().st_size != source.stat().st_size:
                raise ValueError('저장 파일이 원본 영상과 일치하지 않습니다.')
            stream.seek(0)
            with target.open('rb') as saved:
                if file_digest(saved, 'sha256').digest() != file_digest(stream, 'sha256').digest():
                    raise ValueError('저장 파일이 원본 영상과 일치하지 않습니다.')
        _log_upload_saved(job_id, '최종 영상', target, written)
    except (OSError, ValueError, ArchiveError) as error:
        logger.warning(
            '[FileUpload] 최종 영상 저장 실패 · job=%s · 단계=%s · 폴더=%s · %s · %s',
            job_id, stage, destination, type(error).__name__, getattr(error, 'strerror', None) or str(error),
        )
        return ''
    return _upload_public_url(relative_dir / target.name)


def _log_guide(guide_bundle):
    return next((row for row in guide_bundle.get('guides') or ()
                 if type(row.get('index')) is int
                 and re.fullmatch(r'spatial-[0-9]{1,2}\.png', row.get('name') or '')), None)


def publish_video_log_guide(job, metadata, *, config, archive):
    from .video_create_log_delivery import video_create_log_enabled

    options = job['options']
    db_name = options.get('usageDbName')
    if config.get('PREVIS_STORAGE_MODE') != 'server' or config.get('PREVIS_HANDOFF_EXPORT') == '1':
        return
    job_id = job['id']
    if not video_create_log_enabled(db_name, options.get('usageLogEnabled'), options.get('usageLogOverride')):
        log_upload_skipped(job_id, '공간 가이드', 'DB 기록 꺼짐 또는 등록 대상 아님')
        return
    guide = _log_guide(metadata.get('spatialGuides') or {})
    if not guide:
        log_upload_skipped(job_id, '공간 가이드', '저장할 대표 이미지 없음')
        return
    chatbot_id = (options.get('workSettings') or {}).get('chatbotid')
    _publish_guide(archive, config, db_name, chatbot_id, job_id, guide)


def completed_guide_url(metadata, config, db_name, chatbot_id, job_id, archive):
    guide_bundle = metadata.get('spatialGuides') or {}
    guide = _log_guide(guide_bundle)
    target_image = ''
    if guide:
        target_image = _publish_guide(archive, config, db_name, chatbot_id, job_id, guide, log_existing=False)
        if not target_image:
            target_image = f"/api/video/jobs/{job_id}/guides/{guide['index']}"
    return target_image
