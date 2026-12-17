"""Mix attached background music into the completed video."""

import asyncio
from array import array
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from .reference_audio import audio_clips
from ..compat.video_errors import MAX_AUDIO_SECONDS, VideoError


VOICE_ONLY = (
    "Audio: generate only the requested voices, dialogue, or narration. "
    "Do not generate music, instruments, sound effects, or ambient audio."
)


async def _run_audio_tool(*args):
    try:
        process = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError as error:
        raise VideoError("배경음악을 합성하려면 서버에 FFmpeg와 FFprobe가 필요합니다.") from error
    try:
        stdout, _ = await asyncio.wait_for(process.communicate(), 120)
    except TimeoutError as error:
        raise VideoError("배경음악 합성 시간이 초과됐습니다.") from error
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    if process.returncode:
        raise VideoError("영상에 배경음악을 합성하지 못했습니다.")
    return stdout


def _music_filters(assets, selected, mix_mode, *, start_index=0):
    if mix_mode not in ('sequential', 'simultaneous'):
        raise VideoError('첨부 음원 재생 방식을 확인하세요.')
    clips, limits = audio_clips(assets, selected)
    inputs = []
    filters = []
    for index, ((_, path), seconds) in enumerate(zip(clips, limits)):
        inputs.extend(("-i", str(path)))
        filters.append(
            f"[{index + start_index}:a:0]aresample=48000,aformat=channel_layouts=stereo,"
            f"atrim=end_sample={int(seconds * 48000)},asetpts=PTS-STARTPTS[m{index}]"
        )
    tracks = "".join(f"[m{index}]" for index in range(len(clips)))
    if mix_mode == 'simultaneous':
        filters.append(f"{tracks}amix=inputs={len(clips)}:duration=longest:normalize=0,"
                       "alimiter=limit=0.95:level=0,apad[bgm]")
    else:
        filters.append(f"{tracks}concat=n={len(clips)}:v=0:a=1,apad[bgm]")
    return inputs, filters, (max(limits) if mix_mode == "simultaneous" else sum(limits))


async def upload_music_reference(client, assets, options, *, start=0, end):
    inputs, filters, length = _music_filters(
        assets, options["audioAssets"], options.get("audioMixMode", "sequential"))
    end = min(end, length, start + MAX_AUDIO_SECONDS)
    if end <= start:
        return []
    filters.append(f"[bgm]atrim=start={start}:end={end},asetpts=PTS-STARTPTS[reference]")
    with TemporaryDirectory(prefix="wan-music-") as folder:
        path = Path(folder) / "music.wav"
        # Bound the WAV payload while retaining the final mix's exact timing.
        await _run_audio_tool(
            "ffmpeg", "-nostdin", "-v", "error", *inputs,
            "-filter_complex", ";".join(filters), "-map", "[reference]",
            "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", str(path),
        )
        return [await client.upload(path, options["region"], media_type="audio/wav")]


async def inspect_native_audio(candidate):
    streams = await _run_audio_tool(
        "ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=index", "-of", "csv=p=0", str(candidate),
    )
    return bool(streams.strip())


def audio_activity_windows(pcm, allowed_windows, *, sample_rate=8000):
    """Estimate audible energy; this does not classify words, voices or music."""
    samples = array('h')
    samples.frombytes(pcm)
    if sys.byteorder != 'little':
        samples.byteswap()
    # 20 ms stereo blocks. Use combined energy so opposite-phase channels
    # cannot cancel each other as they would in a mono downmix.
    block_size = sample_rate * 2 // 50
    threshold = (32768 * 10 ** (-45 / 20)) ** 2
    activity = []
    start = None
    for offset in range(0, len(samples), block_size):
        block = samples[offset:offset + block_size]
        level_is_audible = sum(value * value for value in block) >= threshold * len(block)
        if level_is_audible and start is None:
            start = offset
        elif start is not None and not level_is_audible:
            activity.append((start / (2 * sample_rate), offset / (2 * sample_rate)))
            start = None
    if start is not None:
        activity.append((start / (2 * sample_rate), len(samples) / (2 * sample_rate)))

    intervals = []
    for left, right in activity:
        if intervals and left - intervals[-1][1] < .12:
            intervals[-1][1] = right
        else:
            intervals.append([left, right])
    intervals = [pair for pair in intervals if pair[1] - pair[0] >= .10]
    outside = []
    for left, right in intervals:
        cursor = left
        for allowed_start, allowed_end in sorted(allowed_windows):
            # Ignore codec/frame boundary bleed within 100 ms.
            if allowed_end + .10 <= cursor:
                continue
            if allowed_start - .10 >= right:
                break
            if allowed_start - .10 - cursor >= .10:
                outside.append([cursor, allowed_start - .10])
            cursor = max(cursor, allowed_end + .10)
        if right - cursor >= .10:
            outside.append([cursor, right])
    def rounded(rows):
        return [[round(left, 3), round(right, 3)] for left, right in rows[:20]]

    return {'status': 'measured', 'scope': 'audio_energy_only', 'thresholdDbfs': -45,
            'duration': round(len(samples) / (2 * sample_rate), 3),
            'firstActivity': round(intervals[0][0], 3) if intervals else None,
            'activityWindows': rounded(intervals), 'outsideDialogueWindows': rounded(outside),
            'outsideDialogueCount': len(outside)}


async def inspect_audio_activity(candidate, allowed_windows):
    try:
        pcm = await _run_audio_tool(
            'ffmpeg', '-nostdin', '-v', 'error', '-i', str(candidate), '-map', '0:a:0',
            '-ac', '2', '-ar', '8000', '-t', '120', '-f', 's16le', 'pipe:1')
    except VideoError:
        return {'status': 'unavailable', 'reason': 'audio_decode_failed'}
    if not pcm:
        return {'status': 'unavailable', 'reason': 'no_audio_samples'}
    return audio_activity_windows(pcm, allowed_windows)


async def extract_music_reference(source, duration, output):
    if not await inspect_native_audio(source):
        return False
    await _run_audio_tool(
        "ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(source),
        "-map", "0:a:0", "-t", str(min(duration, MAX_AUDIO_SECONDS)),
        "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", str(output),
    )
    return True


async def remove_native_audio(candidate):
    output = candidate.with_suffix(".muted.mp4")
    try:
        await _run_audio_tool(
            "ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(candidate),
            "-map", "0:v:0", "-c:v", "copy", "-an", "-movflags", "+faststart", str(output),
        )
        output.replace(candidate)
    finally:
        output.unlink(missing_ok=True)


async def keep_audio_in_windows(candidate, windows):
    if not windows:
        await remove_native_audio(candidate)
        return
    # aeval evaluates each sample, so the mute does not depend on audio frame size.
    active = '+'.join(f'gte(t,{left:g})*lt(t,{right:g})' for left, right in windows)
    output = candidate.with_suffix(".dialogue.mp4")
    try:
        await _run_audio_tool(
            "ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(candidate),
            "-map", "0:v:0", "-map", "0:a:0", "-c:v", "copy",
            "-af", f"aeval=exprs='val(ch)*gt({active},0)':channel_layout=same",
            "-c:a", "aac", "-movflags", "+faststart", str(output),
        )
        output.replace(candidate)
    finally:
        output.unlink(missing_ok=True)


async def mix_background_music(candidate, assets, selected, *, mix_mode='sequential'):
    inputs, filters, _ = _music_filters(assets, selected, mix_mode, start_index=1)
    has_audio = await inspect_native_audio(candidate)
    if has_audio:
        filters.extend((
            "[0:a:0]aresample=48000,aformat=channel_layouts=stereo,volume=0.8,apad[voice]",
            "[voice][bgm]amix=inputs=2:normalize=0,alimiter=limit=0.95:level=0[mixed]",
        ))
    output = candidate.with_suffix(".bgm.mp4")
    try:
        await _run_audio_tool(
            "ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(candidate), *inputs,
            "-filter_complex", ";".join(filters), "-map", "0:v:0",
            "-map", "[mixed]" if has_audio else "[bgm]",
            "-c:v", "copy", "-c:a", "aac", "-shortest", "-movflags", "+faststart",
            str(output),
        )
        output.replace(candidate)
    finally:
        output.unlink(missing_ok=True)
