"""Voice studio HTTP API. Existing video requests opt in through their audio assets."""
import asyncio
import logging
from secrets import compare_digest
import os
from pathlib import Path
from random import randrange
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from typing_extensions import Annotated

from .audio import MAX_UPLOAD, process_audio
from .providers import MODELS, SpeechError, configured_providers
from .store import VoiceStore
from .usage import VoiceUsageSettings, queue_voice_usage


ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Script = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Provider = Literal["qwen", "elevenlabs"]
Language = Literal["ko", "en", "ja", "zh"]
PROFILE_FIELDS = {
    "accent": "억양 및 지역", "description": "음성 설명", "range": "음역", "timbre": "음색",
    "resonance": "공명", "texture": "질감", "phonation": "발성", "pronunciation": "발음",
    "pace": "말하기 속도", "intonation": "억양 변화", "breathing": "호흡", "personality": "성격",
    "speakingStyle": "말투", "maturity": "성숙도", "exclude": "제외 특성",
}
DESIGN_ACCENT = "서울 표준어"
DESIGN_TARGET_SECONDS = 5
DESIGN_SAMPLE = "안녕하세요. 오늘 날씨가 참 좋네요. 오후에 같이 걸을까요?"
# Voice Design v4 requires at least 100 input characters.
ELEVENLABS_DESIGN_SAMPLE = (
    f"{DESIGN_SAMPLE} "
    "저는 점심을 먹고 공원에 들를 생각이에요. 바람이 조금 불긴 해도 햇살은 따뜻하더라고요. "
    "시간 괜찮으시면 역 앞에서 만나요. 혹시 늦으실 것 같으면 편하게 연락 주세요."
)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Profile(Input):
    name: ShortText
    gender: Literal["male", "female", "other"] | None = None
    age: int | None = Field(None, ge=1, le=120)
    language: Language = "ko"
    accent: ShortText | None = None
    description: str | None = Field(None, max_length=1000)
    range: ShortText | None = None
    timbre: ShortText | None = None
    resonance: ShortText | None = None
    texture: ShortText | None = None
    phonation: ShortText | None = None
    pronunciation: ShortText | None = None
    pace: ShortText | None = None
    intonation: ShortText | None = None
    breathing: ShortText | None = None
    personality: ShortText | None = None
    speakingStyle: ShortText | None = None
    maturity: ShortText | None = None
    exclude: ShortText | None = None


class Design(VoiceUsageSettings):
    provider: Provider = "qwen"
    mode: Literal["design", "preset"] = "design"
    profile: Profile
    text: Script | None = None
    targetSeconds: float = Field(DESIGN_TARGET_SECONDS, ge=2, le=45)
    count: int = Field(3, ge=1, le=5)
    seed: int | None = Field(None, ge=0, le=2147483647)
    speaker: Literal["Sohee", "Vivian", "Ryan", "Ono_Anna"] | None = None


class SaveVoice(Input):
    sampleId: UUID
    profile: Profile
    active: bool = True


class Binding(Input):
    voiceId: UUID | None


class Dialogue(VoiceUsageSettings):
    provider: Provider
    text: Script
    version: int | None = Field(None, ge=1)
    direction: str = Field("", max_length=500)
    seed: int | None = Field(None, ge=0, le=2147483647)
    speaker: ShortText | None = None
    start: float | None = Field(None, ge=0)
    end: float | None = Field(None, gt=0)


class VideoAudio(Input):
    targetSeconds: Literal[3, 5, 10] | None = None


def design_prompt(profile):
    entry = profile.model_dump(exclude_none=True)
    language = {"ko": "한국어", "en": "영어", "ja": "일본어", "zh": "중국어"}[entry["language"]]
    fields = []
    if accent := entry.get("accent"):
        fields.append(accent)
    if gender := entry.get("gender"):
        fields.append({"male": "남성", "female": "여성", "other": "기타 성별"}[gender])
    if age := entry.get("age"):
        fields.append(f"{age}세")
    if description := (entry.get("description") or "").strip():
        fields.append(f"목소리와 말투의 상세 설명: {description.rstrip('. ')}")
    else:
        fields.extend(f"{label} {entry[key]}" for key, label in PROFILE_FIELDS.items()
                      if key not in ("accent", "description", "exclude") and entry.get(key))
    fields.append(f"{language} 일상 대화로 말한다. 지정한 음역과 속도, 억양을 살리면서 목과 턱에는 힘을 주지 않는다")
    if excluded := entry.get("exclude"):
        fields.append(f"제외할 특성: {excluded.rstrip('. ')}")
    fields.append("배경음악과 효과음 없이 가까이서 들리는 깨끗한 단일 음성")
    return ". ".join(fields) + "."


def studio_profile(profile):
    return profile.model_copy(update={"language": "ko", "accent": DESIGN_ACCENT})


def public_sample(data):
    return {key: value for key, value in data.items() if key != "previewId"}


def create_voice_router(root: Path, *, video_assets=None, character_profiles=None, providers=None,
                        server_mode=False, usage_outbox=None):
    auth = HTTPBasic(auto_error=False, realm="Voice Studio")
    password = os.getenv("VOICE_STUDIO_PASSWORD", "")
    allow_local_without_login = os.getenv("VOICE_STUDIO_LOCAL_NO_AUTH") == "1"

    async def authorize(request: Request, credentials: HTTPBasicCredentials | None = Depends(auth)):
        if getattr(request.state, 'production_console_authenticated', False):
            return
        if (
            allow_local_without_login
            and request.client and request.client.host in {"127.0.0.1", "::1"}
            and request.url.hostname in {"127.0.0.1", "localhost", "::1"}
            and request.url.port == 9000
            and request.headers.get("origin") in {None, f"http://{request.url.netloc}"}
            and request.headers.get("sec-fetch-site") in {None, "none", "same-origin"}
            and not any(name in request.headers for name in ("forwarded", "x-forwarded-for", "x-forwarded-host"))
        ):
            return
        if not password:
            if server_mode:
                raise HTTPException(503, "운영 보이스 스튜디오의 접근 비밀번호를 설정하세요.")
            return
        if not credentials or credentials.username != "voice" or not compare_digest(
            credentials.password.encode(), password.encode()
        ):
            raise HTTPException(401, "보이스 스튜디오 로그인 정보가 필요합니다.",
                                headers={"WWW-Authenticate": 'Basic realm="Voice Studio"'})

    router = APIRouter(prefix="/api/voices", tags=["voice-assets"], dependencies=[Depends(authorize)])
    router.authorize = authorize
    store = VoiceStore(root)
    engines = configured_providers() if providers is None else providers
    slots = asyncio.Semaphore(2)
    remote_registration = asyncio.Lock()
    logger = logging.getLogger("uvicorn.error")

    def model_id(name, mode):
        return getattr(engines.get(name), "model_id", MODELS[name][mode])

    def supports_seed(name):
        return getattr(engines.get(name), "seed_supported", True)

    async def register_usage(body, job_id, mode, calls, samples):
        try:
            settings = VoiceUsageSettings.model_validate(body.model_dump(include=set(VoiceUsageSettings.model_fields)))
            return await asyncio.to_thread(
                queue_voice_usage, usage_outbox, settings, job_id, f"voice_{mode}",
                getattr(engines.get(body.provider), "billing_provider", body.provider),
                model_id(body.provider, mode), calls, samples,
            )
        except Exception as error:
            logger.warning("[보이스 사용량] 기록 준비 실패 · 작업 %s · %s", job_id, type(error).__name__)
            return "queue_error"

    def get_model(name, mode, seed=None):
        if mode not in MODELS[name]:
            raise HTTPException(422, "선택한 모델에서 지원하지 않는 작업입니다.")
        if seed is not None and name == "elevenlabs" and mode == "clone":
            raise HTTPException(422, "ElevenLabs 대사 생성 경로에서는 시드를 지정할 수 없습니다.")
        if name not in engines:
            raise HTTPException(503, "선택한 음성 모델의 서버 연결 또는 API 키를 설정하세요.")
        if seed is not None and not supports_seed(name):
            raise HTTPException(422, "선택한 음성 모델의 연결 방식은 시드를 지원하지 않습니다.")
        return engines[name]

    async def stored(method, *args):
        try:
            return await asyncio.to_thread(method, *args)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    def persist(content, record):
        try:
            audio, data, derived = process_audio(content, references=record["kind"] != "dialogue")
        except RuntimeError as exc:
            raise HTTPException(503, str(exc)) from None
        if clip := record.get("clip"):
            data["fitsWindow"] = data["duration"] <= clip["end"] - clip["start"] + 0.01
        return public_sample(store.add_sample(content, audio, derived, {**record, **data}))

    @router.get("/config")
    async def config():
        profiles = character_profiles() if character_profiles else {}
        return {"providers": [{"id": key, "models": {mode: model_id(key, mode) for mode in modes},
                               "configured": key in engines, "seed": supports_seed(key), "direction": False}
                              for key, modes in MODELS.items()],
                "designDefaults": {"language": "ko", "accent": DESIGN_ACCENT,
                                   "targetSeconds": DESIGN_TARGET_SECONDS, "sample": DESIGN_SAMPLE,
                                   "elevenlabsSample": ELEVENLABS_DESIGN_SAMPLE},
                "databaseDefaults": VoiceUsageSettings().model_dump(mode="json"),
                "characters": [{"id": key, "label": value["label"], "profile": {
                    "name": value["name"], "age": value.get("age"), "gender": value.get("gender"),
                    **value.get("voice", {}),
                }} for key, value in profiles.items()]}

    @router.get("")
    async def library():
        return await stored(store.library)

    @router.get("/samples")
    async def samples(offset: int = Query(0, ge=0), limit: int = Query(10, ge=1, le=50)):
        result = await stored(store.samples, offset, limit)
        result["samples"] = [public_sample(row) for row in result["samples"]]
        return result

    @router.post("/design", status_code=201)
    async def design(body: Design, background: BackgroundTasks):
        engine = get_model(body.provider, body.mode, body.seed)
        seed = body.seed
        if seed is None and supports_seed(body.provider):
            seed = randrange(2**31)
        text = ELEVENLABS_DESIGN_SAMPLE if body.provider == "elevenlabs" else DESIGN_SAMPLE
        profile = studio_profile(body.profile)
        instruction = design_prompt(profile)
        if body.provider != "elevenlabs":
            instruction += f". 샘플은 자연스러운 일상 속도로 약 {DESIGN_TARGET_SECONDS}초 분량으로 말한다."
        job_id = uuid4()
        calls, rows = [], []
        usage_callback = {"on_usage": calls.append} if usage_outbox and body.usageLogEnabled else {}
        try:
            async with slots:
                generated = await engine.generate(
                    body.mode, text=text, language=profile.language, instruction=instruction,
                    count=body.count, seed=seed, speaker=body.speaker, **usage_callback)
                for sample in generated:
                    rows.append(await stored(persist, sample.audio, {
                        "kind": body.mode, "provider": body.provider, "model": model_id(body.provider, body.mode),
                        "jobId": str(job_id),
                        "profile": profile.model_dump(exclude_none=True), "transcript": text,
                        "prompt": instruction, "previewId": sample.preview_id,
                        "options": {"seed": seed, "targetSeconds": DESIGN_TARGET_SECONDS, "speaker": body.speaker},
                    }))
        except SpeechError as exc:
            raise HTTPException(502, str(exc)) from None
        finally:
            registration = await register_usage(body, job_id, body.mode, calls, rows)
        if registration == "queued":
            background.add_task(usage_outbox.flush)
        return {"samples": rows, "jobId": str(job_id), "databaseRegistration": registration}

    @router.post("/upload", status_code=201)
    async def upload(file: UploadFile = File(...), transcript: str = Form("", max_length=2000)):
        try:
            if Path(file.filename or "").suffix.lower() not in (".wav", ".mp3"):
                raise HTTPException(422, "WAV 또는 MP3 파일을 선택하세요.")
            content = await file.read(MAX_UPLOAD + 1)
        finally:
            await file.close()
        return await stored(persist, content, {"kind": "upload", "model": None, "transcript": transcript.strip()})

    @router.get("/samples/{sample_id}/audio/{filename}")
    async def audio(sample_id: UUID, filename: str, download: bool = False):
        path = await stored(store.sample, sample_id, filename)
        return FileResponse(path, media_type="audio/wav" if path.suffix == ".wav" else "audio/mpeg",
                            filename=path.name if download else None, headers={"Cache-Control": "private, no-store"})

    @router.post("", status_code=201)
    async def create(body: SaveVoice):
        return await stored(store.save_voice, body.sampleId, studio_profile(body.profile).model_dump(exclude_none=True), body.active)

    @router.put("/{voice_id}")
    async def update(voice_id: UUID, body: SaveVoice):
        return await stored(store.save_voice, body.sampleId, studio_profile(body.profile).model_dump(exclude_none=True), body.active, voice_id)

    @router.get("/{voice_id}/versions")
    async def versions(voice_id: UUID):
        return await stored(store.history, voice_id)

    @router.put("/characters/{character_id}")
    async def bind(character_id: str, body: Binding):
        if character_profiles and character_id not in character_profiles():
            raise HTTPException(404, "등록된 캐릭터 에셋을 찾을 수 없습니다.")
        await stored(store.bind, character_id, body.voiceId)
        return {"characterId": character_id, "voiceId": body.voiceId}

    @router.get("/characters/{character_id}")
    async def character_voice(character_id: str):
        record = await stored(store.library)
        voice_id = record["bindings"].get(character_id)
        voice = await stored(store.voice, voice_id) if voice_id else None
        return {"characterId": character_id, "voice": voice if voice and voice["active"] else None}

    async def export_audio(sample_id, target_seconds, provenance):
        if video_assets is None:
            raise HTTPException(503, "영상 음원 에셋 저장소가 연결되지 않았습니다.")
        sample = await stored(store.sample, sample_id)
        file = f"ref-{target_seconds}.wav" if target_seconds else "representative.wav"
        path = await stored(store.sample, sample_id, file)
        duration = sample["duration"] if target_seconds is None else next(
            item["duration"] for item in sample["derivatives"] if item["targetSeconds"] == target_seconds)
        asset = await stored(lambda: video_assets.write_asset(path.read_bytes(), "audio", f"{sample_id}.wav",
                              ".wav", "audio/wav", duration=duration, voiceSampleId=str(sample_id), **provenance))
        return asset, duration

    @router.post("/{voice_id}/reference", status_code=201)
    async def voice_reference(voice_id: UUID, body: VideoAudio, version: int | None = Query(None, ge=1)):
        voice = await stored(store.voice, voice_id, version)
        if not (await stored(store.voice, voice_id))["active"]:
            raise HTTPException(409, "사용 중지된 보이스입니다.")
        source = await stored(store.sample, voice["sampleId"])
        seconds = body.targetSeconds
        if seconds is None and source["duration"] > 15:
            seconds = next((item["targetSeconds"] for item in reversed(source["derivatives"])), None)
            if seconds is None:
                raise HTTPException(422, "HappyWan용으로 2~15초 대표 음원 또는 파생 음원이 필요합니다.")
        if seconds is None and source["duration"] < 2:
            raise HTTPException(422, "HappyWan 참조 음원은 2초 이상이어야 합니다.")
        asset, _ = await export_audio(voice["sampleId"], seconds,
                                      {"voiceAssetId": str(voice_id), "voiceVersion": voice["version"]})
        return {"asset": asset, "videoOptions": {
            "provider": "replicate_video", "model": "alibaba/happywan", "assets": [asset["id"]],
            "audioMode": "voice_reference", "voiceEnabled": True, "musicEnabled": False,
        }}

    @router.post("/samples/{sample_id}/video-audio", status_code=201)
    async def video_audio(sample_id: UUID, body: VideoAudio):
        sample = await stored(store.sample, sample_id)
        provenance = {"voiceAssetId": sample["voiceId"], "voiceVersion": sample["voiceVersion"]} if sample.get("voiceId") else {}
        asset, duration = await export_audio(sample_id, body.targetSeconds, provenance)
        clip = sample.get("clip")
        return {"asset": asset, "voiceClip": {"assetId": asset["id"], **clip}
                if clip and duration <= clip["end"] - clip["start"] + 0.01 else None}

    @router.post("/{voice_id}/dialogue", status_code=201)
    async def dialogue(voice_id: UUID, body: Dialogue, background: BackgroundTasks):
        engine = get_model(body.provider, "clone", body.seed)
        if body.direction.strip():
            raise HTTPException(422, "대사 음원 생성에서 별도 발성 지시는 지원하지 않습니다.")
        clip = None
        if any(value is not None for value in (body.speaker, body.start, body.end)):
            if body.speaker is None or body.start is None or body.end is None or body.start >= body.end:
                raise HTTPException(422, "화자와 시작·종료 시간을 모두 확인하세요.")
            clip = {"speaker": body.speaker, "start": body.start, "end": body.end}
        voice = await stored(store.voice, voice_id, body.version)
        if not (await stored(store.voice, voice_id))["active"]:
            raise HTTPException(409, "사용 중지된 보이스입니다.")
        source = await stored(store.sample, voice["sampleId"])
        path = await stored(store.sample, voice["sampleId"], "representative.wav")
        reference = await asyncio.to_thread(path.read_bytes)
        profile = Profile.model_validate(voice["profile"])
        job_id = uuid4()
        calls, rows = [], []
        usage_callback = {"on_usage": calls.append} if usage_outbox and body.usageLogEnabled else {}
        try:
            async with slots:
                remote_id = None
                if body.provider == "elevenlabs":
                    async with remote_registration:
                        remote_id = await stored(store.remote_voice, voice_id, voice["version"], body.provider)
                        if not remote_id:
                            remote_id = await engine.create_voice(profile.name, source.get("previewId"), reference)
                            remote_id = await stored(store.remote_voice, voice_id, voice["version"], body.provider, remote_id)
                generated = await engine.generate(
                    "clone", text=body.text, language=profile.language, instruction=body.direction.strip(),
                    seed=body.seed, reference=reference, transcript=source.get("transcript"), voice_id=remote_id,
                    **usage_callback)
                sample = await stored(persist, generated[0].audio, {
                    "kind": "dialogue", "provider": body.provider, "model": model_id(body.provider, "clone"),
                    "voiceId": str(voice_id), "voiceVersion": voice["version"], "transcript": body.text,
                    "jobId": str(job_id),
                    "referenceSampleId": voice["sampleId"], "prompt": body.direction, "clip": clip,
                    "options": {"seed": body.seed},
                })
                rows.append(sample)
        except SpeechError as exc:
            raise HTTPException(502, str(exc)) from None
        finally:
            registration = await register_usage(body, job_id, "clone", calls, rows)
        if registration == "queued":
            background.add_task(usage_outbox.flush)
        return {**sample, "databaseRegistration": registration}

    return router
