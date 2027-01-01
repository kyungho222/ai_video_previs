"""Local asset image generation, independent of the video service."""
import asyncio
import json
import logging
import os
import re
import time
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from dotenv import dotenv_values
from fastapi import APIRouter, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from PIL import Image, ImageOps
from PIL.PngImagePlugin import PngInfo
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ai_video.video_higgsfield_jutsu.python_backend.assets.character_provenance import character_png_metadata
from ai_video.video_higgsfield_jutsu.python_backend.integrations.openai_accounts import (
    AccountRoutingError, openai_accounts,
)
from ai_video.video_higgsfield_jutsu.python_backend.policy.prompt_filter import (
    PromptFilterError, attach_presentation_rules, filter_user_prompts,
)
from ai_video.video_higgsfield_jutsu.python_backend.usage.usage_database import (
    UsageDatabase, usage_database_allowed,
)
from ai_video.video_higgsfield_jutsu.python_backend.usage.video_create_log_images import (
    UPLOAD_DOMAIN_BY_DATABASE, publish_design_asset_png,
)
from .character_photo import (
    CharacterPhotoRoute, PHOTO_MAX_COUNT, load_photo_references, review_photos,
)
from .database import DEFAULT_CHATBOT_ID, DEFAULT_DB_NAME, register_generation
from .description import describe_asset
from .history import asset_filename, asset_paths, delete_history, list_history, save_history, write_file
from .provider import (
    DEFAULT_STYLE, MAX_IMAGE_BYTES, MODEL, QUALITY, RENDER_STYLES, AssetProviderError, generate_png, image_attempt,
)

ROOT = Path(__file__).resolve().parents[2]
PUBLIC_DIR = ROOT / "ai_video/video_higgsfield_jutsu/public"
AssetKind = Literal["character", "background", "object"]
TARGET_PNG_BYTES = 1_000_000
logger = logging.getLogger("uvicorn.error")
ASSET_KIND_LABELS = {"character": "캐릭터", "background": "배경", "object": "사물"}
REGISTRATION_LABELS = {
    "disabled": "꺼짐", "writes_disabled": "쓰기 비활성",
    "call_failed": "호출 실패로 생략", "queued": "등록 대기", "queue_error": "등록 대기 실패",
}
DEFAULT_CHATBOT_BY_DATABASE = {
    DEFAULT_DB_NAME: DEFAULT_CHATBOT_ID,
    "dev_user": "651ac4ef-9f0f-44d4-9f54-1062bd0194ea",
}


@dataclass(frozen=True)
class ImageProfile:
    direction: str
    aspect_ratio: str = "16:9"
    size: tuple[int, int] = (1672, 941)
    generation_size: str = "1664x944"

    def metadata(self) -> dict:
        return {
            "width": self.size[0],
            "height": self.size[1],
            "aspectRatio": self.aspect_ratio,
            "format": "PNG",
        }


PROFILES: dict[AssetKind, ImageProfile] = {
    "character": ImageProfile(
        "Create one character reference sheet with exactly six panels. "
        "The left panel fills about 40% of the canvas and spans its full height. "
        "Fill the left panel with a newly rendered, centered frontal studio portrait from an eye-level camera. "
        "The head is upright and square to the lens, with zero yaw, pitch, and roll. The gaze is straight "
        "into the lens, the eye line is level, the facial midline is vertical, and the shoulders are level "
        "and face the camera. Use a natural portrait perspective and preserve individual facial asymmetry. "
        "On the upper right, place a side profile of the face and a rear view of the head, in that order. "
        "On the lower right, "
        "place three equally scaled body-and-outfit reference views in front, side, and back order. "
        "Preserve the character's torso, both arms, both hands, legs, and shoes under normal perspective "
        "occlusion. Bare forearms extend naturally from the short sleeves and hands rest beside the thighs. "
        "The only absent body regions in these panels are the neck and everything above it. "
        "Generate a complete empty shirt neckline and shoulders with no neck, head, face, or hair attached. "
        "Show a clear strip of pure white background above the fully visible collar in each panel. "
        "Keep the collar, shoulders, arms, and shoes clear "
        "of the panel borders. Head views belong exclusively in the three upper and left portrait panels. "
        "Preserve the same person's identity, age, hairstyle, skin tone, and body proportions. "
        "Use a plain white short-sleeve T-shirt, charcoal long trousers, and white sneakers "
        "consistently across the sheet. Use a bright white backdrop and even studio lighting. "
        "Separate the panels with thin dividers. Keep the sheet free of text, labels, and watermarks.",
    ),
    "background": ImageProfile(
        "Create one environment reference sheet with exactly five panels in two horizontal rows. "
        "The upper row is one full-width wide establishing shot spanning about 60% of the canvas height. "
        "Show the entire location, its spatial layout, and its key features from this anchor view. "
        "Divide the bottom row into four equal-width panels in this exact left-to-right order: "
        "the anchor view's left side, the anchor view's right side, a reverse eye-level view looking back "
        "toward the anchor camera, and a high overhead view showing the complete spatial layout. "
        "All five views depict the same location, preserving the positions and scale of its architecture, "
        "entrances, windows, furniture, and props. Keep materials, colors, light direction, time of day, "
        "and weather consistent. For interiors, make the furniture and entrances easy to locate. "
        "For exteriors, clearly show terrain, routes, and landmarks. Use the setting described by the user. "
        "Keep the location free of people and animals. Separate each panel with a thin divider. "
        "Keep the sheet free of text, labels, and watermarks.",
    ),
    "object": ImageProfile(
        "Create one object reference sheet with exactly three equal-width panels in one row. "
        "Show the same single object in front, side, and rear view, in that left-to-right order. "
        "Show its entire silhouette in each view with margin around every edge. "
        "Align the scale and floor baseline across all three views. Preserve the object's shape, "
        "dimensions, proportions, color, materials, and design details. Clearly show relevant functional "
        "features such as buttons, handles, zippers, and joints where each view exposes them. "
        "Use a bright white backdrop and even studio lighting. Keep the sheet free of people, hands, "
        "environment scenery, and unrelated props. Separate the panels with thin dividers. "
        "Keep the sheet free of text, labels, and watermarks.",
    ),
}


class AssetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: AssetKind
    prompt: str
    db_name: str = DEFAULT_DB_NAME
    chatbotid: str = DEFAULT_CHATBOT_ID
    mb_id: str | None = None
    sourceAssetId: UUID | None = None
    usageLogEnabled: bool = Field(default=True, strict=True)
    style: str = DEFAULT_STYLE

    @field_validator("style")
    @classmethod
    def validate_style(cls, value: str) -> str:
        if value not in RENDER_STYLES:
            raise ValueError("등록된 이미지 스타일을 선택하세요.")
        return value

    @field_validator("db_name")
    @classmethod
    def validate_database(cls, value: str) -> str:
        value = value.strip()
        if not usage_database_allowed(value, override=True):
            raise ValueError("콘솔에서 허용하는 DB 이름을 입력하세요.")
        return value

    @field_validator("chatbotid")
    @classmethod
    def validate_chatbot(cls, value: str) -> str:
        value = value.strip()
        if not 1 <= len(value) <= 36:
            raise ValueError("챗봇 ID는 1~36자로 입력하세요.")
        return value

    @field_validator("mb_id")
    @classmethod
    def validate_member_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if len(value) > 50:
            raise ValueError("회원 ID는 50자 이내로 입력하세요.")
        return value or None

    @field_validator("prompt")
    @classmethod
    def validate_prompt(cls, value: str) -> str:
        value = value.strip()
        if not 1 <= len(value) <= 4000:
            raise ValueError("이미지 설명은 1~4,000자로 입력하세요.")
        return value


class CharacterPhotoRequest(AssetRequest):
    kind: Literal["character"] = "character"
    prompt: str = "첨부 이미지를 기준으로 캐릭터 디자인 시트 제작"
    sourceAssetId: None = None


class HistoryEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    kind: AssetKind


class HistoryDeletion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[HistoryEntry] = Field(min_length=1, max_length=1000)


def require_same_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin is not None and origin != str(request.base_url).rstrip("/"):
        raise HTTPException(403, "에셋 생성 페이지와 같은 주소에서 요청하세요.")


def environment_config() -> dict:
    return {
        **dotenv_values(ROOT / ".env"),
        **dotenv_values(ROOT / "ai_video/video_higgsfield_jutsu/.env"),
        **os.environ,
    }


def encode_asset_png(image: Image.Image, *, pnginfo: PngInfo | None = None) -> bytes:
    with BytesIO() as output:
        image.save(output, format="PNG", optimize=True, pnginfo=pnginfo)
        smallest = output.getvalue()
        if len(smallest) <= TARGET_PNG_BYTES:
            return smallest

        for step in (4, 8, 12, 16, 24, 32):
            levels = [min(255, ((value + step // 2) // step) * step) for value in range(256)]
            output.seek(0)
            output.truncate()
            with image.point(levels * 3) as reduced:
                reduced.save(output, format="PNG", optimize=True, pnginfo=pnginfo)
            candidate = output.getvalue()
            if len(candidate) <= TARGET_PNG_BYTES:
                return candidate
            if len(candidate) < len(smallest):
                smallest = candidate
        return smallest


def save_png(path: Path, contents: bytes, profile: ImageProfile, *,
             photo_reference_character: UUID | None = None) -> tuple[int, int]:
    with Image.open(BytesIO(contents)) as image:
        native_size = image.size
        if image.format != "PNG":
            raise AssetProviderError("공급사 이미지가 PNG 형식과 일치하지 않습니다.")
        image.verify()

    width, height = native_size
    target_width, target_height = profile.size
    ratio_difference = abs((width / height) / (target_width / target_height) - 1)
    if ratio_difference > 0.03:
        raise AssetProviderError(f"공급사 이미지가 요청한 {profile.aspect_ratio} 화면비와 일치하지 않습니다.")
    with Image.open(BytesIO(contents)) as image, image.convert("RGB") as rgb:
        rgb.info.clear()
        with ImageOps.pad(rgb, profile.size, Image.Resampling.LANCZOS, color="white") as sheet:
            metadata = character_png_metadata(photo_reference_character) if photo_reference_character else None
            contents = encode_asset_png(sheet, pnginfo=metadata)

    write_file(path, contents)
    return native_size


def read_background_source(folder: Path, asset_id: UUID, work: dict) -> bytes:
    for path in asset_paths(folder / "background", asset_id):
        try:
            if not path.is_file():
                continue
            record = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
            source_work = record.get("work") if isinstance(record, dict) else None
            if not isinstance(source_work, dict) or any(
                source_work.get(key) != work[key] for key in ("db_name", "chatbotid")
            ):
                continue
            with path.open("rb") as stream:
                content = stream.read(MAX_IMAGE_BYTES + 1)
            if content.startswith(b"\x89PNG\r\n\x1a\n") and len(content) <= MAX_IMAGE_BYTES:
                return content
        except (OSError, ValueError):
            continue
    raise HTTPException(404, "수정할 배경 이미지를 찾을 수 없습니다.")


def create_asset_router(
    *, output_root: Path, config: dict, transport: httpx.AsyncBaseTransport | None = None,
    integrated: bool = False,
) -> APIRouter:
    folder = output_root.resolve()
    server_mode = integrated and config.get("PREVIS_STORAGE_MODE") == "server"
    writes_enabled = config.get("ASSET_DB_WRITE_ENABLED", "1") == "1" and all(
        config.get(key) for key in ("MARIA_DB_HOST", "MARIA_DB_PORT", "MARIA_DB_USER", "MARIA_DB_PASSWORD")
    )
    outbox = UsageDatabase(config, folder / ".db-outbox.sqlite3") if writes_enabled else None

    @asynccontextmanager
    async def lifespan(_app):
        worker = asyncio.create_task(outbox.run()) if outbox is not None else None
        try:
            yield
        finally:
            if worker is not None:
                worker.cancel()
                with suppress(asyncio.CancelledError):
                    await worker

    router = APIRouter(lifespan=lifespan, route_class=CharacterPhotoRoute)
    generation_lock = asyncio.Lock()
    storage_lock = asyncio.Lock()
    database_by_domain = {domain: db for db, domain in UPLOAD_DOMAIN_BY_DATABASE.items()}

    def request_database(request: Request) -> str | None:
        if not server_mode:
            return None
        tenant = getattr(request.state, "tenant_db_name", None)
        if tenant is None:
            origin = urlsplit(request.headers.get("origin", ""))
            host = origin.hostname or ""
            if origin.scheme == "https" and re.fullmatch(r"[a-z0-9][a-z0-9_-]*\.han\.kr", host):
                tenant = database_by_domain.get(host, host.split(".", 1)[0])
        if not usage_database_allowed(tenant, override=True):
            raise HTTPException(403, "운영 에셋 페이지의 테넌트를 확인할 수 없습니다.")
        return tenant

    def asset_folder(database: str | None) -> Path:
        return folder / database if database else folder

    def image_url(request: Request, kind: AssetKind, asset_id: str | UUID) -> str:
        params = {"kind": kind, "asset_id": asset_id}
        if integrated:
            return str(request.app.url_path_for("asset_image", **params))
        return str(request.url_for("asset_image", **params))

    @router.get("/api/assets/profiles")
    async def profiles(request: Request):
        database = request_database(request)
        return {
            "model": MODEL,
            "quality": QUALITY,
            "profiles": {kind: profile.metadata() for kind, profile in PROFILES.items()},
            "style": RENDER_STYLES[DEFAULT_STYLE]["label"],
            "defaultStyle": DEFAULT_STYLE,
            "styles": [{"id": key, "label": value["label"]} for key, value in RENDER_STYLES.items()],
            "database": {"db_name": database or DEFAULT_DB_NAME,
                         "chatbotid": DEFAULT_CHATBOT_BY_DATABASE.get(database or DEFAULT_DB_NAME, ""),
                         "tenantLocked": database is not None, "writesEnabled": writes_enabled},
        }

    @router.get("/api/assets/history")
    async def asset_history(request: Request, offset: int = Query(0, ge=0), limit: int = Query(10, ge=1, le=48)):
        directory = asset_folder(request_database(request))
        async with storage_lock:
            records, next_offset = await asyncio.to_thread(list_history, directory, PROFILES, offset, limit)
        for record in records:
            record["imageUrl"] = image_url(request, record["kind"], record["id"])
        return {"items": records, "nextOffset": next_offset}

    @router.delete("/api/assets/history")
    async def remove_history(payload: HistoryDeletion, request: Request):
        if not server_mode:
            require_same_origin(request)
        directory = asset_folder(request_database(request))
        entries = [(item.kind, item.id) for item in payload.items]
        async with storage_lock:
            deleted, failed = await asyncio.to_thread(delete_history, directory, entries, config=config)
        return {"deleted": deleted, "failed": failed}

    async def generate_asset(payload: AssetRequest, request: Request, photos: list[UploadFile] | None = None):
        if not server_mode:
            require_same_origin(request)
        database = request_database(request)
        if database and "db_name" in payload.model_fields_set and payload.db_name != database:
            raise HTTPException(403, "운영 페이지의 DB와 요청에 지정한 DB가 다릅니다.")
        chatbot_id = payload.chatbotid
        if database and "chatbotid" not in payload.model_fields_set:
            chatbot_id = DEFAULT_CHATBOT_BY_DATABASE.get(database)
            if chatbot_id is None:
                raise HTTPException(422, "이 테넌트의 챗봇 ID를 입력하세요.")
        directory = asset_folder(database)
        if generation_lock.locked():
            raise HTTPException(429, "이미지를 생성 중입니다. 완료 후 다시 요청하세요.")
        if payload.sourceAssetId is not None and payload.kind != "background":
            raise HTTPException(422, "기존 이미지 수정은 배경 에셋에서 사용할 수 있습니다.")
        profile = PROFILES[payload.kind]
        work = {
            "db_name": database or payload.db_name,
            "chatbotid": chatbot_id,
            "usageLogEnabled": payload.usageLogEnabled,
        }
        asset_id = uuid4()
        filename = asset_filename(asset_id)
        path = directory / payload.kind / filename
        photo_character_id = asset_id if photos and payload.style == "photo" else None
        style = {"id": payload.style, "label": RENDER_STYLES[payload.style]["label"]}
        details = None
        description_usage = None
        failure = None
        operation = "생성"
        if photos:
            operation = "사진 변환"
        elif payload.sourceAssetId is not None:
            operation = "수정"
        started = time.monotonic()
        logger.info("[에셋] %s 시작 · 작업 %s · %s · DB %s",
                    operation, asset_id, ASSET_KIND_LABELS[payload.kind], work["db_name"])
        async with generation_lock:
            try:
                async with openai_accounts.scope(database):
                    review = await filter_user_prompts(
                        payload.prompt, api_key=config.get("OPENAI_API_KEY"), transport=transport, shortform=False,
                    )
                    token = await openai_accounts.resolve_openai_key((config.get("OPENAI_API_KEY") or "").strip())
            except PromptFilterError as error:
                if error.status_code == 422:
                    reason = ("프롬프트 인젝션 의심" if "prompt_injection" in error.categories
                              else "입력 프롬프트 검사 미통과")
                    logger.info("[에셋] %s 차단 · 작업 %s\n  %s", operation, asset_id, reason)
                else:
                    logger.warning("[에셋] %s 실패 · 작업 %s\n  입력 프롬프트 검사 서비스 오류", operation, asset_id)
                raise HTTPException(error.status_code, detail=str(error)) from None
            except AccountRoutingError:
                logger.warning("[에셋] %s 실패 · 작업 %s\n  OpenAI 계정 조회 또는 설정 실패",
                               operation, asset_id)
                raise HTTPException(503, "에셋 생성에 사용할 OpenAI 계정 설정을 확인하세요.") from None
            if not token:
                logger.warning("[에셋] %s 실패 · 작업 %s\n  OpenAI API 키 미설정", operation, asset_id)
                raise HTTPException(503, "서버에 OpenAI API 키를 설정하세요.")
            source_images = ()
            if photos:
                try:
                    source_images = await load_photo_references(photos)
                    await review_photos(
                        source_images, transport,
                        allow_artwork=RENDER_STYLES[payload.style].get("allow_character_artwork", False),
                    )
                except HTTPException as error:
                    logger.info("[에셋] 사진 변환 중단 · 작업 %s\n  사진 검사 · HTTP %s",
                                asset_id, error.status_code)
                    raise
            elif payload.sourceAssetId is not None:
                async with storage_lock:
                    try:
                        background = await asyncio.to_thread(
                            read_background_source, directory, payload.sourceAssetId, work,
                        )
                        source_images = (background,)
                    except HTTPException:
                        logger.info("[에셋] 수정 실패 · 작업 %s\n  수정할 배경 이미지 없음", asset_id)
                        raise
            attempt = image_attempt(payload.prompt, profile, payload.style, kind=payload.kind,
                                    source_images=source_images, character_photo=bool(photos))
            attempt.payload["prompt"] = attach_presentation_rules(attempt.payload["prompt"], review["generationRules"])
            try:
                async with asyncio.timeout(220):
                    async with httpx.AsyncClient(
                        timeout=httpx.Timeout(210, connect=10), follow_redirects=False,
                        trust_env=False, transport=transport,
                    ) as client:
                        contents = await generate_png(client, token, attempt)
            except (TimeoutError, httpx.TimeoutException):
                failure = (504, "이미지 생성 결과를 기다리다 시간이 초과됐습니다.")
                if not attempt.error_code:
                    attempt.error_code = "TimeoutError"
                    attempt.response["error_code"] = attempt.error_code
            except httpx.HTTPStatusError as error:
                status = error.response.status_code
                message = ("이미지 공급사가 OpenAI 인증을 거부했습니다 (HTTP 401). "
                           "선택된 계정의 서버 키를 확인하세요." if status == 401 else
                           f"이미지 공급사 요청에 실패했습니다 (HTTP {status}).")
                failure = (502, message)
            except AssetProviderError as error:
                failure = (502, str(error))
            except (httpx.RequestError, ValueError):
                failure = (502, "이미지 공급사 연결 또는 응답을 확인하지 못했습니다.")

            if failure is None:
                description, description_usage = await describe_asset(
                    contents, payload.kind, str(asset_id), transport,
                )
                try:
                    async with storage_lock:
                        native_width, native_height = await asyncio.to_thread(
                            save_png, path, contents, profile,
                            photo_reference_character=photo_character_id,
                        )
                        public_url = await asyncio.to_thread(
                            publish_design_asset_png, config, work["db_name"], chatbot_id, str(asset_id), path,
                        )
                        details = await asyncio.to_thread(
                            save_history, path, prompt=payload.prompt, model=MODEL, work=work, style=style,
                            description=description, public_url=public_url,
                            metadata={
                                **profile.metadata(),
                                "nativeWidth": native_width,
                                "nativeHeight": native_height,
                                "fileSizeBytes": path.stat().st_size,
                            },
                        )
                except AssetProviderError as error:
                    failure = (502, str(error))
                except (ValueError, OSError, SyntaxError, Image.DecompressionBombError):
                    failure = (500, "생성 이미지 또는 이력을 저장하지 못했습니다.")

        registration = await asyncio.to_thread(
            register_generation, outbox, requested=payload.usageLogEnabled,
            work={**work, "mb_id": payload.mb_id}, job_id=str(asset_id),
            usage=attempt.usage(str(asset_id)), saved=details,
            description_usage=description_usage,
        )
        trace = {
            "jobId": str(asset_id),
            "style": style,
            "diagnostics": attempt.diagnostics(),
            "databaseRegistration": registration,
        }
        db_status = REGISTRATION_LABELS[registration]
        elapsed = time.monotonic() - started
        if failure is not None:
            status, message = failure
            provider_status = attempt.response.get("http_status")
            code = f" · {attempt.error_code}" if attempt.error_code else ""
            request_id = attempt.response.get("request_id")
            request_ref = (f" · 공급사 요청 {request_id}" if isinstance(request_id, str)
                           and re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", request_id) else "")
            phase = "이미지 저장" if status == 500 else "이미지 생성"
            upstream = f" · 공급사 HTTP {provider_status}" if provider_status and provider_status >= 400 else ""
            logger.warning("[에셋] %s 실패 · 작업 %s · %.2f초\n  %s · HTTP %s%s%s%s · DB %s",
                           operation, asset_id, elapsed, phase, status, upstream, code, request_ref, db_status)
            return JSONResponse({"detail": message, **trace}, status_code=status)

        upload_status = ("운영 저장 완료" if details.get("publicUrl") else "운영 저장 실패"
                         if config.get("PREVIS_STORAGE_MODE") == "server" else "로컬 저장 완료")
        logger.info("[에셋] %s 완료 · 작업 %s · %.2f초\n  %s · 한 줄 설명 %s · DB %s",
                    operation, asset_id, elapsed, upload_status,
                    "완료" if details.get("description") else "미생성", db_status)
        return {
            **({"publicUploadStatus": "saved" if details.get("publicUrl") else "failed"}
               if config.get("PREVIS_STORAGE_MODE") == "server" else {}),
            "id": asset_id,
            "kind": payload.kind,
            "filename": filename,
            **details,
            **trace,
            "imageUrl": image_url(request, payload.kind, asset_id),
        }

    @router.post("/api/assets/generate", status_code=201)
    async def generate(payload: AssetRequest, request: Request):
        return await generate_asset(payload, request)

    @router.post("/api/assets/character-from-photo", status_code=201)
    async def character_from_photo(request: Request, settings: str = Form(...),
                                   photo: list[UploadFile] = File(...)):
        if not 1 <= len(photo) <= PHOTO_MAX_COUNT:
            raise HTTPException(422, f"캐릭터 사진은 1~{PHOTO_MAX_COUNT}장까지 첨부하세요.")
        try:
            payload = CharacterPhotoRequest.model_validate_json(settings)
        except ValidationError:
            raise HTTPException(422, "캐릭터 사진 변환 설정을 확인하세요.") from None
        return await generate_asset(payload, request, photo)

    @router.get("/api/assets/images/{kind}/{asset_id}", name="asset_image")
    async def asset_image(kind: AssetKind, asset_id: UUID, request: Request):
        directory = asset_folder(request_database(request))
        for path in asset_paths(directory / kind, asset_id):
            if path.is_file():
                return FileResponse(
                    path, media_type="image/png", filename=asset_filename(asset_id),
                    content_disposition_type="inline",
                )
        raise HTTPException(404, "저장된 이미지를 찾지 못했습니다.")

    return router


def create_app(*, output_root: Path | None = None, transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    app = FastAPI(title="에셋 생성")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]"])
    app.include_router(create_asset_router(
        output_root=output_root or ROOT / "generated-assets", config=environment_config(), transport=transport,
    ))

    @app.get("/", include_in_schema=False)
    @app.get("/asset-creator.html", include_in_schema=False)
    async def page():
        return FileResponse(PUBLIC_DIR / "asset-creator.html", headers={"Cache-Control": "no-store"})

    @app.get("/workspace-shortcuts.css", include_in_schema=False)
    @app.get("/workspace-shortcuts.js", include_in_schema=False)
    async def frontend_asset(request: Request):
        filename = request.url.path.rsplit("/", 1)[-1]
        return FileResponse(PUBLIC_DIR / filename)

    return app
