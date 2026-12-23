"""Speech provider boundary. GPU dependencies only live in the worker."""
import base64
from dataclasses import dataclass
import os
from time import monotonic
from typing import Callable, Protocol
from urllib.parse import quote

import httpx


MODELS = {
    "qwen": {"design": "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign",
             "clone": "Qwen/Qwen3-TTS-12Hz-1.7B-Base",
             "preset": "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice"},
    "elevenlabs": {"design": "eleven_ttv_v4", "clone": "eleven_v4"},
}

ELEVENLABS_DESIGN_RECORDING = (
    "Dry, full-band studio voice with natural low and high frequencies. "
    "No telephone, intercom, walkie-talkie, radio EQ, distortion, or echo."
)
ELEVENLABS_DESIGN_GUIDANCE = 4.0


@dataclass(frozen=True)
class Sample:
    audio: bytes
    preview_id: str | None = None


@dataclass(frozen=True)
class SpeechUsage:
    candidate_count: int
    latency_ms: int
    quantity: int | None = None
    credits: int | None = None
    request_id: str | None = None
    duration: float | None = None


class SpeechError(RuntimeError):
    pass


class SpeechProvider(Protocol):
    async def generate(self, mode: str, *, text: str, language: str, instruction: str,
                       count: int = 1, seed: int | None = None, speaker: str | None = None,
                       reference: bytes | None = None, transcript: str | None = None,
                       voice_id: str | None = None,
                       on_usage: Callable[[SpeechUsage], None] | None = None) -> list[Sample]: ...


def decode_audio(encoded):
    try:
        return base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError):
        raise SpeechError("음성 공급사의 오디오 응답을 해석하지 못했습니다.") from None


class WorkerProvider:
    def __init__(self, name, url):
        self.name = name
        self.url = url.rstrip("/")

    async def generate(self, mode, *, text, language, instruction, count=1, seed=None,
                       speaker=None, reference=None, transcript=None, voice_id=None, on_usage=None):
        body = dict(provider=self.name, mode=mode, text=text, language=language,
                    instruction=instruction, count=count, seed=seed, speaker=speaker,
                    reference=base64.b64encode(reference).decode() if reference else None,
                    transcript=transcript)
        try:
            started = monotonic()
            async with httpx.AsyncClient(timeout=httpx.Timeout(600, connect=5)) as client:
                response = await client.post(f"{self.url}/synthesize", json=body)
                response.raise_for_status()
                if on_usage:
                    on_usage(SpeechUsage(count, round((monotonic() - started) * 1000)))
                samples = [Sample(decode_audio(item)) for item in response.json()["samples"]]
                if len(samples) != count:
                    raise SpeechError("음성 서버의 후보 수가 요청과 다릅니다.")
                return samples
        except httpx.HTTPStatusError as exc:
            raise SpeechError(f"음성 서버가 생성 요청을 처리하지 못했습니다 (HTTP {exc.response.status_code}).") from None
        except (httpx.RequestError, KeyError, ValueError, TypeError):
            raise SpeechError("음성 서버 연결 또는 응답을 확인하세요.") from None


class ElevenLabsProvider:
    def __init__(self, api_key):
        self.api_key = api_key

    async def request(self, path, **kwargs):
        try:
            async with httpx.AsyncClient(base_url="https://api.elevenlabs.io/v1",
                                         headers={"xi-api-key": self.api_key}, timeout=120) as client:
                response = await client.post(path, **kwargs)
                response.raise_for_status()
                return response
        except httpx.HTTPStatusError as exc:
            raise SpeechError(f"ElevenLabs 요청에 실패했습니다 (HTTP {exc.response.status_code}).") from None
        except httpx.RequestError:
            raise SpeechError("ElevenLabs에 연결하지 못했습니다.") from None

    async def create_voice(self, name, preview_id, reference):
        if preview_id:
            response = await self.request("/text-to-voice", json={
                "voice_name": name, "voice_description": "Korean character voice for video production.",
                "generated_voice_id": preview_id,
            })
        else:
            response = await self.request("/voices/add", data={"name": name},
                                          files={"files": ("reference.wav", reference, "audio/wav")})
        try:
            return response.json()["voice_id"]
        except (ValueError, KeyError, TypeError):
            raise SpeechError("ElevenLabs 보이스 ID를 확인하지 못했습니다.") from None

    @staticmethod
    def report_usage(callback, response, text, started, count, duration=None):
        if callback:
            credits = response.headers.get("character-cost", "")
            callback(SpeechUsage(count, round((monotonic() - started) * 1000), quantity=len(text),
                                 credits=int(credits) if credits.isascii() and credits.isdigit() and len(credits) < 12 else None,
                                 request_id=response.headers.get("request-id") or None, duration=duration))

    async def generate(self, mode, *, text, language, instruction, count=1, seed=None,
                       speaker=None, reference=None, transcript=None, voice_id=None, on_usage=None):
        if mode == "clone":
            started = monotonic()
            response = await self.request("/text-to-speech/" + quote(voice_id, safe=""),
                                          json={"text": text, "language_code": language,
                                                "model_id": MODELS["elevenlabs"]["clone"]})
            self.report_usage(on_usage, response, text, started, 1)
            return [Sample(response.content)]
        try:
            samples = []
            # Keep recording requirements ahead of user text so the API limit can't drop them.
            description = f"{ELEVENLABS_DESIGN_RECORDING} {instruction}"[:1000]
            # The API produces up to three previews per request.
            for batch in range((count + 2) // 3):
                started = monotonic()
                response = await self.request("/text-to-voice/design", json={
                    "voice_description": description, "text": text,
                    "model_id": MODELS["elevenlabs"]["design"], "language": language,
                    "guidance_scale": ELEVENLABS_DESIGN_GUIDANCE,
                    **({"seed": (seed + batch) % (2**31)} if seed is not None else {}),
                })
                try:
                    previews = response.json()["previews"]
                    durations = [row.get("duration_secs") for row in previews]
                    duration = sum(durations) if durations and all(
                        isinstance(value, (int, float)) and 0 < value <= 90 for value in durations) else None
                except (ValueError, KeyError, TypeError, AttributeError):
                    self.report_usage(on_usage, response, text, started, 0)
                    raise
                self.report_usage(on_usage, response, text, started, len(previews), duration)
                samples.extend(Sample(decode_audio(row["audio_base_64"]), row["generated_voice_id"])
                               for row in previews)
            if len(samples) < count:
                raise SpeechError("ElevenLabs가 요청한 수만큼 후보를 반환하지 않았습니다.")
            return samples[:count]
        except (ValueError, KeyError, TypeError, AttributeError):
            raise SpeechError("ElevenLabs 후보 응답을 해석하지 못했습니다.") from None


def configured_providers():
    workers = {}
    if url := os.getenv("VOICE_QWEN_URL"):
        workers["qwen"] = WorkerProvider("qwen", url)
    if "qwen" not in workers and (token := os.getenv("REPLICATE_API_TOKEN")):
        from .replicate import ReplicateQwenProvider

        workers["qwen"] = ReplicateQwenProvider(token)
    if key := os.getenv("ELEVENLABS_API_KEY"):
        workers["elevenlabs"] = ElevenLabsProvider(key)
    return workers
