"""Build an audio-first timeline locally and attach the same mix to video."""
from dataclasses import dataclass
from hashlib import file_digest
from math import isfinite
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from uuid import uuid4

from ..audio.bgm import _run_audio_tool
from .errors import VideoError
from .errors import MAX_AUDIO_SECONDS, UUID


@dataclass(frozen=True)
class VoiceClip:
    path: Path
    start: float
    end: float
    gain_db: float = 0
    source_start: float | None = None


def _audio_asset(assets, asset_id):
    asset, path = assets.get(asset_id)
    if asset.get('role') != 'audio':
        raise ValueError('화자 음원과 반주는 오디오 에셋으로 등록하세요.')
    return path


def normalize_voice_clips(selected, duration, assets):
    if not isinstance(selected, list) or not 1 <= len(selected) <= 64:
        raise ValueError('voiceClips는 화자별 음원 1~64개를 담은 배열이어야 합니다.')
    if duration > MAX_AUDIO_SECONDS:
        raise ValueError(f'화자별 음원 합성은 {MAX_AUDIO_SECONDS}초 이하 영상에서 사용할 수 있습니다.')
    clips = []
    for clip in selected:
        if not isinstance(clip, dict):
            raise ValueError('화자별 음원에 assetId, speaker, start, end를 지정하세요.')
        asset_id, speaker, start, end = (clip.get(key) for key in ('assetId', 'speaker', 'start', 'end'))
        if (not isinstance(asset_id, str) or not re.fullmatch(UUID, asset_id)
                or not isinstance(speaker, str) or not 1 <= len(speaker.strip()) <= 128
                or type(start) not in (int, float) or type(end) not in (int, float)
                or not 0 <= start < end <= duration):
            raise ValueError('화자별 음원의 에셋 ID, 화자 ID, 시작·종료 시간을 확인하세요.')
        normalized = {'assetId': asset_id, 'speaker': speaker.strip(), 'start': start, 'end': end}
        if 'gainDb' in clip:
            gain = clip['gainDb']
            if type(gain) not in (int, float) or not -60 <= gain <= 12:
                raise ValueError('화자 음량 gainDb는 -60~12 dB의 숫자여야 합니다.')
            normalized['gainDb'] = gain
        if 'sourceStart' in clip:
            source_start = clip['sourceStart']
            if type(source_start) not in (int, float) or not 0 <= source_start < MAX_AUDIO_SECONDS:
                raise ValueError('원본 음원 시작 위치 sourceStart를 초 단위로 확인하세요.')
            normalized['sourceStart'] = source_start
        _audio_asset(assets, asset_id)
        clips.append(normalized)
    return clips


def resolve_voice_clips(assets, selected, cues):
    def key(speaker, start, end):
        return speaker, round(start, 6), round(end, 6)

    windows = {
        key(speaker, cue['start'], cue['end'])
        for cue in cues for speaker in cue.get('speakers', ())
        if cue.get('start') is not None and cue.get('end') is not None
    }
    assigned = [key(clip['speaker'], clip['start'], clip['end']) for clip in selected]
    if not windows or set(assigned) != windows or len(assigned) != len(set(assigned)):
        raise ValueError('확정 발화의 모든 화자와 시작·종료 시간에 음원을 하나씩 연결하세요.')
    if any(not cue.get('speakers') or cue.get('start') is None or cue.get('end') is None for cue in cues):
        raise ValueError('화자 또는 발화 시간이 확정되지 않은 구간이 있습니다.')
    return [
        VoiceClip(_audio_asset(assets, clip['assetId']), clip['start'], clip['end'],
                  gain_db=clip.get('gainDb', 0), source_start=clip.get('sourceStart'))
        for clip in selected
    ]


def _audio_digest(path):
    with path.open('rb') as file:
        return file_digest(file, 'sha256').hexdigest()


async def prepare_voice_master(folder, duration, assets, options, cues):
    voices = resolve_voice_clips(assets, options['voiceClips'], cues)
    music_assets = options.get('audioAssets', []) if options.get('musicEnabled') else []
    music = _audio_asset(assets, music_assets[0]['id']) if music_assets else None
    path = folder / f'voice-master-{uuid4()}.wav'
    await compose_audio_master(path, duration, voices, music)
    voice_versions = []
    for clip in options['voiceClips']:
        asset, _ = assets.get(clip['assetId'])
        if asset.get('voiceAssetId'):
            voice_versions.append({'speaker': clip['speaker'], 'start': clip['start'], 'end': clip['end'],
                                   'voiceAssetId': asset['voiceAssetId'], 'version': asset['voiceVersion']})
    return path, {
        'fileName': path.name, 'sha256': _audio_digest(path),
        'voiceClipCount': len(voices), 'hasMusic': music is not None,
        **({'voiceVersions': voice_versions} if voice_versions else {}),
    }


def saved_voice_master(folder, record):
    name = (record or {}).get('fileName', '')
    if not isinstance(name, str) or not re.fullmatch(rf'voice-master-(?:{UUID})\.wav', name):
        raise VideoError('제출한 화자 합성 음원 기록을 확인할 수 없습니다.')
    path = folder / name
    if not path.is_file() or _audio_digest(path) != record.get('sha256'):
        raise VideoError('제출한 화자 합성 음원이 없거나 변경되었습니다.')
    return path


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
        if not isfinite(length) or length <= 0:
            raise VideoError('발화 음원 길이가 지정된 구간과 맞지 않습니다.')
        if cue.source_start is None:
            if length > window * 2:
                raise VideoError('발화 음원 길이가 지정된 구간과 맞지 않습니다.')
            source_filter = f'atempo={max(1, length / window):.8f},apad,atrim=duration={window:.9f}'
        else:
            if not 0 <= cue.source_start <= length - window + 1 / 24000:
                raise VideoError('원본 화자 음원이 지정한 발화 구간을 모두 포함하지 않습니다.')
            source_filter = (f'atrim=start={cue.source_start:.9f}:duration={window:.9f},'
                             'asetpts=PTS-STARTPTS')
        gain_filter = f'volume={cue.gain_db:.6f}dB,' if cue.gain_db else ''
        inputs.extend(('-i', str(cue.path)))
        filters.append(
            f'[{index}:a:0]aresample=24000,aformat=channel_layouts=mono,'
            f'{source_filter},{gain_filter}adelay={round(cue.start * 1000)}:all=1[voice{index}]')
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
