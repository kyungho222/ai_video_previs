"""Qwen3-TTS hosted on Replicate."""
import asyncio
import base64
import re
from time import monotonic

import httpx

from .providers import Sample, SpeechError, SpeechUsage

_LANGUAGES = {"ko": "Korean", "en": "English", "ja": "Japanese", "zh": "Chinese"}
_MODES = {"design": "voice_design", "preset": "custom_voice", "clone": "voice_clone"}
_MAX_AUDIO_BYTES = 12 * 1024 * 1024


class ReplicateQwenProvider:
    model_id = "qwen/qwen3-tts"
    billing_provider = "replicate"
    seed_supported = False

    def __init__(self, token):
        self.token = token

    async def generate(self, mode, *, text, language, instruction, count=1, seed=None,
                       speaker=None, reference=None, transcript=None, voice_id=None, on_usage=None):
        inputs = {"mode": _MODES[mode], "text": text, "language": _LANGUAGES[language]}
        if mode == "design":
            inputs["voice_description"] = instruction
        elif mode == "preset":
            inputs.update(speaker={"Ono_Anna": "Ono_anna"}.get(speaker, speaker or "Sohee"),
                          style_instruction=instruction)
        elif reference:
            inputs["reference_audio"] = "data:audio/wav;base64," + base64.b64encode(reference).decode("ascii")
            if transcript:
                inputs["reference_text"] = transcript

        samples = []
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(40, connect=10)) as client:
                headers = {"Authorization": f"Bearer {self.token}"}
                endpoint = "https://api.replicate.com/v1"
                for _ in range(count):
                    started = monotonic()
                    async with asyncio.timeout(120):
                        response = await client.post(
                            f"{endpoint}/models/{self.model_id}/predictions",
                            headers={**headers, "Prefer": "wait=20"}, json={"input": inputs},
                        )
                        response.raise_for_status()
                        prediction = response.json()
                        prediction_id = prediction.get("id")
                        if not isinstance(prediction_id, str) or not re.fullmatch(r"[a-z0-9]{10,64}", prediction_id):
                            raise SpeechError("Qwen3-TTS 작업 ID를 확인하지 못했습니다.")
                        while prediction.get("status") in {"starting", "processing"}:
                            await asyncio.sleep(2)
                            response = await client.get(f"{endpoint}/predictions/{prediction_id}", headers=headers)
                            response.raise_for_status()
                            prediction = response.json()
                        if prediction.get("status") != "succeeded":
                            raise SpeechError("Replicate에서 Qwen3-TTS 음성을 생성하지 못했습니다.")
                        if on_usage:
                            on_usage(SpeechUsage(1, round((monotonic() - started) * 1000),
                                                 quantity=len(text), request_id=prediction_id))
                        samples.append(Sample(await self.download(client, prediction.get("output"))))
        except httpx.HTTPStatusError as exc:
            raise SpeechError(f"Qwen3-TTS 요청에 실패했습니다 (HTTP {exc.response.status_code}).") from None
        except (httpx.RequestError, TimeoutError, ValueError, TypeError, AttributeError):
            raise SpeechError("Qwen3-TTS 연결 또는 응답을 확인하세요.") from None
        return samples

    @staticmethod
    async def download(client, output):
        if not isinstance(output, str):
            raise SpeechError("Qwen3-TTS 음원 주소가 없습니다.")
        url = httpx.URL(output)
        if (url.scheme != "https" or url.userinfo or url.port is not None
                or not (url.host == "replicate.delivery" or url.host.endswith(".replicate.delivery"))):
            raise SpeechError("Qwen3-TTS 음원 주소를 확인하지 못했습니다.")
        audio = bytearray()
        async with client.stream("GET", url) as response:
            response.raise_for_status()
            async for chunk in response.aiter_bytes():
                if len(audio) + len(chunk) > _MAX_AUDIO_BYTES:
                    raise SpeechError("Qwen3-TTS 음원 크기가 한도를 초과했습니다.")
                audio.extend(chunk)
        return bytes(audio)
