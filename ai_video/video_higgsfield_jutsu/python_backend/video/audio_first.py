"""Build an audio-first timeline locally and attach the same mix to video."""
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory

from ..bgm import _run_audio_tool
from .errors import VideoError


@dataclass(frozen=True)
class VoiceClip:
    path: Path
    start: float
    end: float


async def compose_audio_master(output: Path, duration: float, voices: list[VoiceClip],
                               music: Path | None = None):
    """Place rendered speech in its cue windows and mix optional accompaniment."""
    if not isfinite(duration) or duration <= 0:
        raise VideoError('선행 음원의 영상 길이가 올바르지 않습니다.')
    if not voices and music is None:
        raise VideoError('합성할 음성이나 음악이 없습니다.')
    inputs, filters = [], []
    for index, cue in enumerate(voices):
        if not 0 <= cue.start < cue.end <= duration:
            raise VideoError('선행 음원의 발화 시간이 올바르지 않습니다.')
        measured = await _run_audio_tool(
            'ffprobe', '-v', 'error', '-show_entries', 'format=duration',
            '-of', 'default=nw=1:nk=1', str(cue.path))
        try:
            length = float(measured)
        except ValueError as error:
            raise VideoError('발화 음원의 길이를 확인할 수 없습니다.') from error
        window = cue.end - cue.start
        if not isfinite(length) or length <= 0 or length > window * 2:
            raise VideoError('발화 음원 길이가 지정된 구간과 맞지 않습니다.')
        inputs.extend(('-i', str(cue.path)))
        filters.append(
            f'[{index}:a:0]aresample=24000,aformat=channel_layouts=mono,'
            f'atempo={max(1, length / window):.8f},apad,atrim=duration={window:.9f},'
            f'adelay={round(cue.start * 1000)}:all=1[voice{index}]')
    tracks = ''.join(f'[voice{i}]' for i in range(len(voices)))
    if music is not None:
        inputs.extend(('-i', str(music)))
        filters.append(f'[{len(voices)}:a:0]aresample=24000,aformat=channel_layouts=mono,'
                       f'volume={0.22 if voices else 1}[music]')
        tracks += '[music]'
    filters.append(tracks + f'amix=inputs={len(voices) + int(music is not None)}:normalize=0,'
                   f'alimiter=limit=0.95:level=0:latency=1,apad,atrim=duration={duration:.9f}[master]')
    with TemporaryDirectory(dir=output.parent) as folder:
        master = Path(folder) / 'master.wav'
        await _run_audio_tool('ffmpeg', '-nostdin', '-v', 'error', *inputs,
                              '-filter_complex', ';'.join(filters), '-map', '[master]',
                              '-t', str(duration), '-c:a', 'pcm_s16le', str(master))
        master.replace(output)


async def attach_audio_master(video: Path, master: Path, output: Path):
    """Keep the original video stream and encode the selected master as AAC."""
    with TemporaryDirectory(dir=output.parent) as folder:
        candidate = Path(folder) / 'video.mp4'
        await _run_audio_tool('ffmpeg', '-nostdin', '-v', 'error', '-i', str(video),
                              '-i', str(master), '-map', '0:v:0', '-map', '1:a:0',
                              '-c:v', 'copy', '-c:a', 'aac', '-movflags', '+faststart', str(candidate))
        candidate.replace(output)
