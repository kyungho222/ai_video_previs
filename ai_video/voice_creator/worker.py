"""Run on a private inference host with the Qwen dependencies."""
import base64
from functools import lru_cache
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from typing import Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from .providers import MODELS


app = FastAPI(title="Voice inference worker")
lock = Lock()
LANGUAGES = {"ko": "Korean", "en": "English", "ja": "Japanese", "zh": "Chinese"}


class Inference(BaseModel):
    provider: Literal["qwen"]
    mode: Literal["design", "clone", "preset"]
    text: str = Field(min_length=1, max_length=2000)
    language: Literal["ko", "en", "ja", "zh"]
    instruction: str = Field(max_length=6000)
    count: int = Field(ge=1, le=5)
    seed: int | None = Field(default=None, ge=0, le=2147483647)
    speaker: Literal["Sohee", "Vivian", "Ryan", "Ono_Anna"] | None = None
    reference: str | None = Field(default=None, max_length=15000000)
    transcript: str | None = Field(default=None, max_length=2000)


@lru_cache(maxsize=1)
def load_model(provider, mode):
    model_id = MODELS[provider][mode]
    import torch
    from qwen_tts import Qwen3TTSModel

    device = os.getenv("VOICE_DEVICE", "cuda:0")
    return Qwen3TTSModel.from_pretrained(
        model_id, device_map=device, dtype=torch.bfloat16 if device.startswith("cuda") else torch.float32,
        attn_implementation="sdpa",
    )


@app.post("/synthesize")
def synthesize(body: Inference):
    if body.mode not in MODELS[body.provider] or (body.mode == "clone" and not body.reference):
        raise HTTPException(422, "지원하지 않는 음성 작업입니다.")
    import soundfile as sf
    import torch

    samples = []
    with lock, TemporaryDirectory() as folder:
        model = load_model(body.provider, body.mode)
        reference = Path(folder) / "reference.wav"
        if body.reference:
            try:
                reference.write_bytes(base64.b64decode(body.reference, validate=True))
            except ValueError:
                raise HTTPException(422, "참조 음원을 확인하세요.") from None
        for index in range(body.count):
            seed = (body.seed + index) % (2**31) if body.seed is not None else None
            if seed is not None:
                torch.manual_seed(seed)
            kwargs = {"text": body.text, "language": LANGUAGES[body.language]}
            if body.mode == "design":
                waveforms, rate = model.generate_voice_design(**kwargs, instruct=body.instruction)
            elif body.mode == "preset":
                waveforms, rate = model.generate_custom_voice(
                    **kwargs, speaker=body.speaker or "Sohee", instruct=body.instruction)
            else:
                waveforms, rate = model.generate_voice_clone(
                    **kwargs, ref_audio=str(reference), ref_text=body.transcript,
                    x_vector_only_mode=not body.transcript)
            output = io.BytesIO()
            sf.write(output, waveforms[0], rate, format="WAV")
            samples.append(base64.b64encode(output.getvalue()).decode())
    return {"samples": samples}
