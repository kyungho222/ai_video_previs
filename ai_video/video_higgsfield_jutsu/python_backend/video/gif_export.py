"""On-demand full-length GIF exports from completed local videos; no AI calls."""
import asyncio
import hashlib
import logging
import os
from pathlib import Path
import subprocess
from uuid import uuid4
from weakref import WeakValueDictionary

from .errors import VideoError

GIF_POLICY = b'gif-full-length-v1-fps10-width480-colors128'
logger = logging.getLogger('uvicorn.error')


def preview_gif_name(job_id):
    return f'preview-{job_id}.gif'


def _ffmpeg(arguments):
    try:
        completed = subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-y', *arguments],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=120,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    except (OSError, subprocess.TimeoutExpired) as error:
        logger.warning('[gif-export] 변환 실행 실패 · %s', type(error).__name__)
        raise VideoError('GIF 변환을 완료하지 못했습니다. FFmpeg 실행 상태를 확인하세요.', status_code=503) from None
    if completed.returncode:
        logger.warning('[gif-export] FFmpeg 종료 코드 %s', completed.returncode)
        raise VideoError('저장된 영상의 GIF 변환에 실패했습니다.', status_code=422)


def _convert(source, directory, filename):
    source, directory = Path(source), Path(directory)
    fingerprint = hashlib.sha256(GIF_POLICY)
    with source.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            fingerprint.update(block)
    directory = directory / fingerprint.hexdigest()
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / filename
    if target.is_file() and not target.is_symlink() and target.stat().st_size > 6:
        with target.open('rb') as stream:
            if stream.read(6) in (b'GIF87a', b'GIF89a'):
                return target
    token = uuid4().hex
    palette = directory / (token + '-palette.png')
    candidate = directory / (token + '-candidate.gif')
    filters = "fps=10,scale=w='min(480,iw)':h=-1:flags=lanczos"
    try:
        # Two passes avoid buffering all full-length frames behind palette generation.
        _ffmpeg(['-i', str(source), '-vf', filters + ',palettegen=max_colors=128:stats_mode=diff',
                 '-frames:v', '1', str(palette)])
        _ffmpeg(['-i', str(source), '-i', str(palette), '-filter_complex',
                 '[0:v]' + filters + '[frames];[frames][1:v]paletteuse=dither=sierra2_4a',
                 '-an', '-loop', '0', str(candidate)])
        if not candidate.is_file() or candidate.stat().st_size <= 6:
            raise VideoError('GIF 변환 결과 파일이 비어 있습니다.', status_code=422)
        with candidate.open('rb') as stream:
            if stream.read(6) not in (b'GIF87a', b'GIF89a'):
                raise VideoError('GIF 변환 결과 형식이 올바르지 않습니다.', status_code=422)
        os.replace(candidate, target)
        return target
    finally:
        palette.unlink(missing_ok=True)
        candidate.unlink(missing_ok=True)


class GifExports:
    def __init__(self):
        self.slots = asyncio.Semaphore(2)
        self.locks = WeakValueDictionary()

    async def get(self, source, directory, filename):
        key = str(Path(directory).resolve())
        lock = self.locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self.locks[key] = lock
        async with lock:
            async with self.slots:
                task = asyncio.create_task(asyncio.to_thread(_convert, source, directory, filename))
                try:
                    return await asyncio.shield(task)
                except asyncio.CancelledError:
                    # A disconnected download must not release the conversion slot
                    # while FFmpeg is still running in the worker thread.
                    try:
                        await task
                    except Exception:
                        pass
                    raise
