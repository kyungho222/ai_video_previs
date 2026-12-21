"""Local asset image generation, independent of the video service."""
import asyncio
import os
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

import httpx
from dotenv import dotenv_values
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from PIL import Image, ImageOps
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ai_video.video_higgsfield_jutsu.python_backend.usage.usage_database import (
    UsageDatabase, usage_database_allowed,
)
from .database import DEFAULT_CHATBOT_ID, DEFAULT_DB_NAME, register_generation
from .description import describe_asset
from .history import asset_filename, asset_paths, delete_history, list_history, save_history, write_file
from .provider import (
    DEFAULT_STYLE, MODEL, RENDER_STYLES, AssetProviderError, generate_png, image_attempt,
)

ROOT = Path(__file__).resolve().parents[2]
AssetKind = Literal["character", "background", "object"]
TARGET_PNG_BYTES = 1_000_000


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
        "Fill that panel with a large straight-on face portrait. On the upper right, place a side "
        "profile of the face and a rear view of the head, in that order. On the lower right, "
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
    usageLogEnabled: bool = Field(default=False, strict=True)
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

    @field_validator("prompt")
    @classmethod
    def validate_prompt(cls, value: str) -> str:
        value = value.strip()
        if not 1 <= len(value) <= 4000:
            raise ValueError("이미지 설명은 1~4,000자로 입력하세요.")
        return value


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


def openai_key() -> str:
    return (environment_config().get("OPENAI_API_KEY") or "").strip()


def encode_asset_png(image: Image.Image) -> bytes:
    with BytesIO() as output:
        image.save(output, format="PNG", optimize=True)
        smallest = output.getvalue()
        if len(smallest) <= TARGET_PNG_BYTES:
            return smallest

        for step in (4, 8, 12, 16, 24, 32):
            levels = [min(255, ((value + step // 2) // step) * step) for value in range(256)]
            output.seek(0)
            output.truncate()
            with image.point(levels * 3) as reduced:
                reduced.save(output, format="PNG", optimize=True)
            candidate = output.getvalue()
            if len(candidate) <= TARGET_PNG_BYTES:
                return candidate
            if len(candidate) < len(smallest):
                smallest = candidate
        return smallest


def save_png(path: Path, contents: bytes, profile: ImageProfile) -> tuple[int, int]:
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
            contents = encode_asset_png(sheet)

    write_file(path, contents)
    return native_size


def create_app(*, output_root: Path | None = None, transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    folder = (output_root or ROOT / "generated-assets").resolve()
    config = environment_config()
    writes_enabled = config.get("ASSET_DB_WRITE_ENABLED") == "1" and all(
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

    app = FastAPI(title="에셋 생성", lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]"])
    generation_lock = asyncio.Lock()
    storage_lock = asyncio.Lock()

    @app.get("/", include_in_schema=False)
    @app.get("/asset-creator.html", include_in_schema=False)
    async def page():
        return FileResponse(Path(__file__).with_name("index.html"))

    @app.get("/workspace-shortcuts.css", include_in_schema=False)
    @app.get("/workspace-shortcuts.js", include_in_schema=False)
    async def workspace_shortcuts(request: Request):
        filename = request.url.path.rsplit("/", 1)[-1]
        return FileResponse(ROOT / "ai_video/video_higgsfield_jutsu/public" / filename)

    @app.get("/api/assets/profiles")
    async def profiles():
        return {
            "model": MODEL,
            "profiles": {kind: profile.metadata() for kind, profile in PROFILES.items()},
            "style": RENDER_STYLES[DEFAULT_STYLE]["label"],
            "defaultStyle": DEFAULT_STYLE,
            "styles": [{"id": key, "label": value["label"]} for key, value in RENDER_STYLES.items()],
            "database": {"db_name": DEFAULT_DB_NAME, "chatbotid": DEFAULT_CHATBOT_ID, "writesEnabled": writes_enabled},
        }

    @app.get("/api/assets/history")
    async def asset_history(request: Request, offset: int = Query(0, ge=0), limit: int = Query(10, ge=1, le=48)):
        async with storage_lock:
            records, next_offset = await asyncio.to_thread(list_history, folder, PROFILES, offset, limit)
        for record in records:
            record["imageUrl"] = str(request.url_for("asset_image", kind=record["kind"], asset_id=record["id"]))
        return {"items": records, "nextOffset": next_offset}

    @app.delete("/api/assets/history")
    async def remove_history(payload: HistoryDeletion, request: Request):
        require_same_origin(request)
        entries = [(item.kind, item.id) for item in payload.items]
        async with storage_lock:
            deleted, failed = await asyncio.to_thread(delete_history, folder, entries)
        return {"deleted": deleted, "failed": failed}

    @app.post("/api/assets/generate", status_code=201)
    async def generate(payload: AssetRequest, request: Request):
        require_same_origin(request)
        token = openai_key()
        if not token:
            raise HTTPException(503, "서버에 OPENAI_API_KEY을 설정하세요.")
        if generation_lock.locked():
            raise HTTPException(429, "이미지를 생성 중입니다. 완료 후 다시 요청하세요.")
        profile = PROFILES[payload.kind]
        work = {
            "db_name": payload.db_name,
            "chatbotid": payload.chatbotid,
            "usageLogEnabled": payload.usageLogEnabled,
        }
        asset_id = uuid4()
        filename = asset_filename(asset_id)
        path = folder / payload.kind / filename
        style = {"id": payload.style, "label": RENDER_STYLES[payload.style]["label"]}
        attempt = image_attempt(payload.prompt, profile, payload.style)
        details = None
        description_usage = None
        failure = None
        async with generation_lock:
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
                failure = (502, f"이미지 공급사 요청에 실패했습니다 (HTTP {error.response.status_code}).")
            except AssetProviderError as error:
                failure = (502, str(error))
            except (httpx.RequestError, ValueError):
                failure = (502, "이미지 공급사 연결 또는 응답을 확인하지 못했습니다.")

            if failure is None:
                description, description_usage = await describe_asset(
                    contents, payload.kind, token, str(asset_id), transport,
                )
                try:
                    async with storage_lock:
                        native_width, native_height = await asyncio.to_thread(save_png, path, contents, profile)
                        details = await asyncio.to_thread(
                            save_history, path, prompt=payload.prompt, model=MODEL, work=work, style=style, description=description,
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
            work=work, job_id=str(asset_id), usage=attempt.usage(str(asset_id)), saved=details,
            description_usage=description_usage,
        )
        trace = {
            "jobId": str(asset_id),
            "style": style,
            "diagnostics": attempt.diagnostics(),
            "databaseRegistration": registration,
        }
        if failure is not None:
            status, message = failure
            return JSONResponse({"detail": message, **trace}, status_code=status)

        return {
            "id": asset_id,
            "kind": payload.kind,
            "filename": filename,
            **details,
            **trace,
            "imageUrl": str(request.url_for("asset_image", kind=payload.kind, asset_id=str(asset_id))),
        }

    @app.get("/api/assets/images/{kind}/{asset_id}", name="asset_image")
    async def asset_image(kind: AssetKind, asset_id: UUID):
        for path in asset_paths(folder / kind, asset_id):
            if path.is_file():
                return FileResponse(
                    path, media_type="image/png", filename=asset_filename(asset_id),
                    content_disposition_type="inline",
                )
        raise HTTPException(404, "저장된 이미지를 찾지 못했습니다.")

    return app
