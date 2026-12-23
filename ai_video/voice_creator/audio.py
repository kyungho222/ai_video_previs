"""Decode, measure and prepare reference audio while preserving the original."""
from array import array
import io
import subprocess
import sys
import wave


MAX_UPLOAD = 12 * 1024 * 1024
RATE = 24000
MAX_SECONDS = 90


def wav_bytes(frames):
    with io.BytesIO() as buffer:
        with wave.open(buffer, "wb") as output:
            output.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
            output.writeframes(frames)
        return buffer.getvalue()


def process_audio(content, *, references):
    if not content or len(content) > MAX_UPLOAD:
        raise ValueError("음원은 12MB 이하여야 합니다.")
    if content.startswith(b"RIFF") and content[8:12] == b"WAVE":
        codec = "wav"
    elif content.startswith(b"ID3") or (len(content) >= 2 and content[0] == 255 and content[1] & 224 == 224):
        codec = "mp3"
    else:
        raise ValueError("WAV 또는 MP3 음원을 읽을 수 없습니다.")
    try:
        decoded = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "pipe",
             "-f", codec, "-i", "pipe:0", "-map", "0:a:0",
             "-vn", "-t", str(MAX_SECONDS + 1), "-ac", "1", "-ar", str(RATE),
             "-f", "s16le", "pipe:1"], input=content, capture_output=True, timeout=30, check=True,
        ).stdout
    except FileNotFoundError:
        raise RuntimeError("FFmpeg가 설치되어 있지 않습니다.") from None
    except (subprocess.TimeoutExpired, subprocess.CalledProcessError):
        raise ValueError("WAV 또는 MP3 음원을 읽을 수 없습니다.") from None
    samples = array("h", decoded)
    if sys.byteorder != "little":
        samples.byteswap()
    if not samples or len(samples) > RATE * MAX_SECONDS:
        raise ValueError("음원은 재생 가능한 90초 이하 파일이어야 합니다.")
    step = RATE // 50
    levels = [max(map(abs, samples[i:i + step])) for i in range(0, len(samples), step)]
    peak = max(levels)
    if peak < 100:
        raise ValueError("유효한 음성을 찾지 못했습니다.")
    threshold = max(100, peak // 100)
    active = [i for i, level in enumerate(levels) if level >= threshold]
    start = max(0, active[0] - 5)
    end = min(len(levels), active[-1] + 6)
    trimmed = samples[start * step:end * step]
    gain = 29204 / peak
    normalized = array("h", (round(s * gain) for s in trimmed))
    if sys.byteorder != "little":
        normalized.byteswap()
    pcm = normalized.tobytes()
    derived = {}
    if references:
        # A cut is usable only once at least 160 ms of below-threshold audio precedes it.
        silence = 0
        boundaries = []
        for index in range(start, end):
            silence = silence + 1 if levels[index] < threshold else 0
            if silence == 8 and index - start > 30:
                boundaries.append((index + 1 - start) * step)
        boundaries.append(len(trimmed))
        for target in (3, 5, 10):
            candidates = [pos for pos in boundaries if abs(pos / RATE - target) <= 1.0]
            if candidates:
                cut = min(candidates, key=lambda pos: abs(pos / RATE - target))
                derived[target] = (wav_bytes(pcm[:cut * 2]), round(cut / RATE, 3))
    return wav_bytes(pcm), {
        "duration": round(len(trimmed) / RATE, 3), "originalDuration": round(len(samples) / RATE, 3),
        "sampleRate": RATE, "channels": 1, "clippedSamples": sum(abs(value) >= 32760 for value in samples),
        "transcriptVerified": False,
    }, derived
