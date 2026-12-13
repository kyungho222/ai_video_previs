"""Mix attached background music into the completed video."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from .reference_audio import audio_clips
from .video_errors import MAX_AUDIO_SECONDS, VideoError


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
