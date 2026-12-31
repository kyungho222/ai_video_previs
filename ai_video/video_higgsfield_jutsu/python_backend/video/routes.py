"""Provider-neutral video HTTP endpoints."""

import asyncio
import json
import re
import time
from uuid import uuid4

import httpx

from fastapi import (
    APIRouter,
    HTTPException,
    Request,
    File,
    Form,
    UploadFile,
)
from fastapi.responses import FileResponse
from pymysql import MySQLError
from ..storage.video_paths import VideoJobPaths
from ..storage.media_archive import MediaExpired, ArchiveError
from ..scenario.sessions import deduplicate_scenario_echo
from ..storage.job_repository import VIDEO_QUEUE_LIMIT
from ..service.pipeline_log import log_message, log_request, logger
from ..scene.scene_flow import FIRST_SCENE_CONTINUITY
from ..spatial.spatial_guides import spatial_guide_budget
from .camera_mp4 import CAMERA_MP4_MODE, REFERENCE_CLIP_SECONDS
from .errors import UUID, MAX_AUDIO_BYTES, MAX_IMAGE_BYTES, AssetError, VideoError
from .media import LimitedUploadRoute, inspect_video
from .prompts import DEFAULT_VIDEO_PROMPT, PROMPT_POLICY_VERSION

from ..spatial.camera_reference import scene_project_id, source_scene_reference
from ..policy.work_settings import request_work_metadata, shortform_text_model
from ..integrations.model_client import shortform_text_available
from ..movie_jobs import track_movie_job
from ..usage.ai_usage import MOVIE_CLIP, VIDEO
from ..usage.usage_registration import (bind_usage_tenant, prepare_video_usage, record_request_usage,
                                       registration_options, same_usage_scope, video_source_usage)
from .models import (registered_video_models, resolve_video_model, supports_video_output, validate_video_input,
                     wan_fallback_resolution)
from .seedance_assembly import uses_seedance_user_template
from ..previs.previs_timeline import bind_source_identity
from ..policy.prompt_filter import check_local_terms, filter_user_prompts, PromptFilterError
from .adapters.wan import WAN_FIRST_FRAME_DURATION
from ..assets.character_provenance import PHOTO_REFERENCE_CHARACTER_WARNING, photo_reference_character_id
from ..integrations.openai_accounts import ACCOUNT_DB_FIELD, AccountRoutingError, openai_accounts, request_account_db


from .results import TERMINAL


SHORTFORM_PHOTO_CHARACTER_LIMIT_ENABLED = True



def _allow_multiple_photo_characters(request, body, config):
    enabled = body.get("allowMultiplePhotoCharacters", False)
    if type(enabled) is not bool:
        raise HTTPException(400, detail="실사 캐릭터 제한 해제 옵션은 boolean이어야 합니다.")
    if not enabled:
        return False

    origin = f"{request.url.scheme}://{request.url.netloc}"
    if (
        config.get("PREVIS_LOCAL_PHOTO_CHARACTER_TEST") != "1"
        or request.client is None
        or request.client.host not in {"127.0.0.1", "::1"}
        or request.url.hostname not in {"localhost", "127.0.0.1", "::1"}
        or request.headers.get("origin") != origin
    ):
        raise HTTPException(403, detail="실사 캐릭터 제한 해제는 로컬 콘솔에서만 사용할 수 있습니다.")
    return True


def _default_reference_mode(capabilities):
    return capabilities.default_reference_mode or next((mode for mode in ("video", "images", "text", "spatial")
                 if mode in capabilities.reference_modes), "images")


def create_video_router(service):
    from .manager import VideoManager
    manager = VideoManager(service)
    service.video_manager = manager
    wan_adapter = manager.adapters.get("wan")
    legacy_video_provider = wan_adapter.capabilities.provider if wan_adapter else manager.client.capabilities.provider
    fallback_adapter = wan_adapter if wan_adapter and wan_adapter.configured else manager.client
    router = APIRouter(route_class=LimitedUploadRoute)
    router.manager = manager
    from ..assets.stylesheet_routes import create_stylesheet_router
    stylesheet_router = create_stylesheet_router(service.config, manager.assets)
    manager.stylesheet_router = stylesheet_router
    router.include_router(stylesheet_router)
    from .gif_export import GifExports, preview_gif_name
    gif_exports = GifExports()

    def default_region(capabilities):
        preferred = service.config.get("VIDEO_REGION") or service.config.get("WAN_REGION")
        return preferred if preferred in capabilities.regions else capabilities.regions[0]

    @router.post("/api/video/assets", status_code=201)
    async def upload_asset(file: UploadFile = File(...), role: str = Form("object"),
                           sourceObjectId: str | None = Form(None), label: str | None = Form(None),
                           appearance: str | None = Form(None), purpose: str | None = Form(None),
                           backgroundCoverage: str | None = Form(None)):
        try:
            limit = MAX_AUDIO_BYTES if role == "audio" else MAX_IMAGE_BYTES
            content = await file.read(limit + 1)
            options = {}
            if sourceObjectId is not None: options['source_object_id'] = sourceObjectId
            if label is not None: options['label'] = label
            if appearance is not None: options['appearance'] = appearance
            if purpose is not None: options['purpose'] = purpose
            if backgroundCoverage is not None: options['background_coverage'] = backgroundCoverage
            asset = await asyncio.to_thread(manager.assets.save, content, role, file.filename, **options)
            return {**asset, "url": "/api/video/assets/" + asset["id"]}
        except AssetError as error:
            raise HTTPException(400, detail=str(error)) from None
        finally:
            await file.close()

    worn_style_slots = asyncio.Semaphore(2)

    @router.post("/api/video/worn-styles")
    async def register_style(request: Request, body: dict):
        from ..spatial.spatial_guides import GuideError, OpenAIGuideImageEditor
        from .worn_styles import register_worn_style
        from ..usage.stage_usage import STAGE_USAGE_SINK

        body = bind_usage_tenant(request, body)
        account = request_account_db(request, body, service.config)
        try:
            context = {**request_work_metadata(body), **registration_options(body)}
        except ValueError as error:
            raise HTTPException(400, detail=str(error)) from None
        receipts = []
        request_id = uuid4().hex
        state = 'failed'
        token = STAGE_USAGE_SINK.set(receipts.append)
        try:
            async with openai_accounts.scope(account):
                async def generate_image(payload):
                    key = await openai_accounts.resolve_openai_key(service.config.get("OPENAI_API_KEY"))
                    editor = OpenAIGuideImageEditor(
                        key,
                        transport=service.transport, usage_stage="worn_style_image",
                    )
                    async with worn_style_slots:
                        return await editor(payload)

                result = await register_worn_style(
                    manager.assets, body.get("characterAssetId"), body.get("wardrobeAssetId"),
                    body.get("name"), generate_image, account=account,
                )
            state = 'completed'
        except FileNotFoundError:
            raise HTTPException(404, detail="선택한 원본 에셋을 찾을 수 없습니다.") from None
        except AssetError as error:
            raise HTTPException(400, detail=str(error)) from None
        except TimeoutError:
            raise HTTPException(409, detail="같은 스타일을 등록 중입니다. 잠시 후 다시 확인하세요.") from None
        except (GuideError, AccountRoutingError, httpx.HTTPError):
            raise HTTPException(502, detail="착용 참조 이미지를 생성하지 못했습니다.") from None
        finally:
            STAGE_USAGE_SINK.reset(token)
            record_request_usage(service, receipts, context, request_id=request_id,
                                 job_type=VIDEO, state=state)
        logger.info("[worn-style] 캐릭터 %s · 복장 %s · 참조 %s · %s",
                    result["characterAssetId"], result["wardrobeAssetId"], result["id"],
                    "기존 참조 재사용" if result["reused"] else "최초 등록")
        return {**result, "url": "/api/video/assets/" + result["id"]}

    @router.get("/api/video/assets/{asset_id}")
    async def asset_file(asset_id: str):
        try:
            asset_metadata, path = manager.assets.get(asset_id)
        except AssetError as error:
            raise HTTPException(400, detail=str(error)) from None
        except FileNotFoundError:
            raise HTTPException(404, detail="선택한 에셋이 없습니다.") from None
        return FileResponse(
            path,
            media_type=asset_metadata.get("mediaType", "image/jpeg"),
            headers={"cache-control": "no-store", "x-content-type-options": "nosniff"},
        )

    catalog_lock = asyncio.Lock()
    catalog = []
    catalog_status = "unavailable"
    catalog_expires = 0.0

    async def central_video_catalog():
        nonlocal catalog, catalog_status, catalog_expires
        async with catalog_lock:
            if time.monotonic() >= catalog_expires:
                try:
                    rows = await asyncio.to_thread(registered_video_models, manager.model_adapters)
                    wan = manager.adapters.get("wan")
                    catalog = [
                        {**row, "fallbackProvider": "wan", "fallbackModel": wan.capabilities.model}
                        if wan is not None
                        else row
                        for row in rows
                    ]
                    catalog_status = "ready"
                except (MySQLError, OSError, ValueError, KeyError, TypeError) as error:
                    catalog_status = "stale" if catalog else "unavailable"
                    logger.warning("[video-catalog] %s", type(error).__name__)
                catalog_expires = time.monotonic() + (60 if catalog_status == "ready" else 15)
            return catalog, catalog_status

    @router.get("/api/video/config")
    async def config(provider: str | None = None, model: str | None = None, duration: int | None = None):
        if model is None and provider in manager.adapters:
            # Keep older provider-only configuration clients working.
            model = manager.adapters[provider].capabilities.model
        default = manager.default_for(duration=duration) if provider is None and model is None else fallback_adapter
        adapter, selection = resolve_video_model(manager.model_adapters, default, provider, model)
        capabilities = adapter.capabilities
        registry_models, registry_status = await central_video_catalog()
        return {
            "configured": adapter.configured,
            "registryModels": registry_models,
            "registryStatus": registry_status,
            "provider": capabilities.provider,
            "directionProvider": capabilities.direction_provider,
            "videoModelSelection": selection,
            "model": capabilities.model,
            "models": [
                {
                    "provider": name,
                    "model": item.capabilities.model,
                    "label": item.capabilities.label,
                    "configured": item.configured,
                    "strictSelection": item.capabilities.strict_selection,
                }
                for (name, _), item in manager.model_adapters.items()
            ],
            "maxConcurrentJobs": service.max_concurrent_jobs,
            "maxQueuedJobs": VIDEO_QUEUE_LIMIT,
            "defaultPrompt": DEFAULT_VIDEO_PROMPT,
            "promptPolicyVersion": PROMPT_POLICY_VERSION,
            "region": default_region(capabilities),
            "regions": list(capabilities.regions),
            "resolutions": list(capabilities.resolutions),
            "durationChoices": list(capabilities.duration_choices),
            "durationByResolution": dict(capabilities.duration_by_resolution),
            "durationByReference": dict(capabilities.duration_by_reference),
            "referenceNote": capabilities.reference_note,
            "assetOnlyMin": capabilities.asset_only_min,
            "strictSelection": capabilities.strict_selection,
            "minDuration": capabilities.min_duration,
            "maxDuration": capabilities.request_max_duration,
            "referenceClipSeconds": (REFERENCE_CLIP_SECONDS if capabilities.provider == "wan"
                                     else capabilities.max_duration if capabilities.max_sequence_duration else None),
            "referenceModes": list(capabilities.reference_modes),
            "spatialGuidesConfigured": bool(service.config.get("OPENAI_API_KEY")),
            "identityComparisonModes": (
                (["compare_references"] if "video" in capabilities.reference_modes else [])
                + (
                    ["compare_first_frame"]
                    if "spatial_motion" in capabilities.reference_modes
                    and "references" in capabilities.spatial_inputs
                    else []
                )
            ),
            "defaultReferenceMode": _default_reference_mode(capabilities),
            "defaultCharacterMotion": "independent",
            "cameraReferenceRequiresScene": True,
            "defaultGuideSelection": "key_scenes_v1",
            "referenceImageLimit": capabilities.reference_image_limit,
            "referenceAudioLimit": capabilities.reference_audio_limit,
            "spatialInputFormats": list(capabilities.spatial_inputs),
            "message": (
                "영상 참조 입력 설정을 확인하세요."
                if adapter.configured
                else "선택한 영상모델의 API 인증을 설정하세요."
            ),
        }

    @router.get("/api/video/previs/{source_id}/video")
    async def historical_previs_video(source_id: str):
        # Read-only playback for existing usage history.
        try:
            _, path = manager.previs.get(source_id)
        except MediaExpired as error:
            raise HTTPException(410, detail=str(error)) from None
        except FileNotFoundError:
            raise HTTPException(404, detail="등록된 프리비즈 파일이 없습니다.") from None
        except VideoError as error:
            raise HTTPException(400, detail=str(error)) from None
        return FileResponse(path, media_type="video/mp4",
                            headers={"cache-control": "no-store", "x-content-type-options": "nosniff"})

    @router.get("/api/video/sources")
    async def sources():
        results = []
        for job_id, data in service.store.completed_sources():
            media = []
            for index, item in enumerate(data.get("media", [])):
                if item.get("mediaType") == "video/mp4":
                    archived = item.get("archive")
                    if archived:
                        try:
                            service.archive.path(archived["key"])
                        except (MediaExpired, FileNotFoundError):
                            continue
                        archived = service.archive.record(archived['key']) or archived
                    media.append(
                        {
                            "name": item["name"],
                            "mediaType": "video/mp4",
                            "url": f"/api/jobs/{job_id}/media/{index}",
                            **({"expiresAt": archived["expiresAt"]} if archived else {}),
                            "videoSource": {"jobId": job_id, "mediaIndex": index},
                            "wanSource": {"jobId": job_id, "mediaIndex": index},
                        }
                    )
                    media[-1]["scenePrompt"] = service.store.scene_prompt(job_id)
                    media[-1]["sourceDuration"] = data.get("duration", 5)
                    if data.get("workSettings"):
                        media[-1]["workSettings"] = data["workSettings"]
            if media:
                results.append({"message": "저장된 프리비즈 · " + job_id[:8], "media": media, "intentQuality": data.get("intentQuality")})
        known = {
            (item["videoSource"]["jobId"], item["videoSource"]["mediaIndex"])
            for result in results
            for item in result["media"]
        }
        archived = await asyncio.to_thread(service.archive.previs_results)
        for item in archived:
            job_id, index = item["jobId"], item["mediaIndex"]
            if (job_id, index) in known:
                continue
            try:
                info = await asyncio.to_thread(inspect_video, item["path"])
            except (VideoError, OSError):
                continue
            source = {"jobId": job_id, "mediaIndex": index}
            reference = source_scene_reference(service, source)
            work_settings = reference.get("workSettings")
            results.append(
                {
                    "message": "보관된 프리비즈 · " + job_id[:8],
                    "intentQuality": reference.get("intentQuality"),
                    "media": [
                        {
                            "name": f"previs-{job_id}-{index}.mp4",
                            "mediaType": "video/mp4",
                            "url": f"/api/jobs/{job_id}/media/{index}",
                            "expiresAt": item["expiresAt"],
                            "videoSource": source,
                            "wanSource": source,
                            "scenePrompt": service.store.scene_prompt(job_id),
                            "sourceDuration": info["duration"],
                            **({"workSettings": work_settings} if work_settings else {}),
                        }
                    ],
                }
            )
        return {"results": results}

    @router.post("/api/video/generate", status_code=202)
    @log_request("영상 생성")
    @track_movie_job("video", service=service)
    async def generate(request: Request):
        if len(await request.body()) > 65536:
            raise HTTPException(413, detail="입력이 너무 깁니다.")
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, detail="JSON 요청 형식을 확인하세요.") from None
        if not isinstance(body, dict):
            raise HTTPException(400, detail="영상 생성 설정을 입력하세요.")
        allow_multiple_photo_characters = _allow_multiple_photo_characters(request, body, service.config)
        body = bind_usage_tenant(request, body)
        from .request_defaults import inherit_video_request
        body, resolved_source, previous_job, request_defaults = inherit_video_request(
            body, manager, service, read_reference=source_scene_reference)
        source_reference = source_scene_reference(service, body["source"]) or {}
        if source_reference.get("previsExecution") == "spatial_v1":
            from ..previs.previs_reference import ensure_video_reference
            try:
                ensure_video_reference(source_reference)
            except ValueError as error:
                raise HTTPException(409, detail=str(error)) from None
        usage_source = video_source_usage(service, body["source"], source_reference)
        previous_options = previous_job["options"] if previous_job else {}
        source_snapshot = previous_options if previous_job else source_reference
        saved_settings = (source_snapshot.get('workSettings') if previous_job else usage_source.get('workSettings')) or {}
        saved_identity = dict(saved_settings)
        if previous_options.get('usageDbName'):
            saved_identity['db_name'] = previous_options['usageDbName']
        if not same_usage_scope(saved_identity, body):
            if previous_job:
                raise HTTPException(409, detail="기존 영상 작업의 DB 또는 챗봇 ID는 변경할 수 없습니다.")
            saved_settings = {key: value for key, value in saved_settings.items() if key == 'model'}
            saved_identity = {}
        for key in ('db_name', 'chatbotid'):
            if saved_identity.get(key):
                body.setdefault(key, saved_identity[key])
        account_db = request_account_db(request, body, service.config)
        previous_account = previous_options.get(ACCOUNT_DB_FIELD)
        if previous_account is not None and previous_account != account_db:
            raise HTTPException(403, detail="기존 영상 작업과 OpenAI 계정이 일치하지 않습니다.")
        from ..assets.stylesheet_assets import normalize_stylesheet_selection, StylesheetError
        try:
            sheet_selection = normalize_stylesheet_selection(body)
        except StylesheetError as error:
            raise HTTPException(error.status, detail=str(error)) from None
        request_id = body.get("requestId")
        if type(body.get('allowUnverifiedGuides', False)) is not bool:
            raise HTTPException(400, detail='가이드 강제 진행 옵션은 boolean이어야 합니다.')
        prompt, duration, resolution = (
            body.get(k) for k in ("prompt", "duration", "resolution")
        )
        prompt = deduplicate_scenario_echo(prompt)
        if not isinstance(request_id, str) or not re.fullmatch(UUID, request_id):
            raise HTTPException(400, detail="요청 ID가 올바르지 않습니다.")
        from ..scenario.sessions import MAX_PRODUCTION_CHARS
        limit = MAX_PRODUCTION_CHARS if source_snapshot.get("scenarioDirection") else 8000
        if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= limit:
            raise HTTPException(400, detail=f"영상 지시를 1~{limit}자로 입력하세요.")
        try:
            check_local_terms(prompt, defer_profanity=True)
        except PromptFilterError as error:
            raise HTTPException(error.status_code, detail=str(error)) from None
        if (
            type(duration) is not int
            or duration <= 0
            or not isinstance(resolution, str)
            or ("region" in body and not isinstance(body["region"], str))
        ):
            raise HTTPException(
                400, detail="영상 길이(양의 정수), 해상도, API 키 리전을 확인하세요."
            )
        source = body.get("source")
        try:
            work_metadata = request_work_metadata(body)
        except ValueError as error:
            raise HTTPException(400, detail=str(error)) from None
        source_record = source_snapshot
        work_settings = {**saved_settings, **work_metadata} or None
        timing_mode = body.get('timingMode', source_record.get('timingMode'))
        if timing_mode not in (None, 'fixed', 'event'):
            raise HTTPException(400, detail="영상 시간 배분 방식을 확인하세요.")
        if previous_job and timing_mode != source_record.get('timingMode'):
            raise HTTPException(409, detail="기존 영상 작업의 시간 배분 방식이 다릅니다.")
        if timing_mode == 'event' and not source_record.get('scenarioDirection'):
            raise HTTPException(400, detail="사건 중심 시간 배분에 사용할 확정 씬 연출이 없습니다.")
        chat_model = shortform_text_model()
        if work_settings:
            work_settings = {**work_settings, "model": chat_model}
        previous_options = previous_job["options"] if previous_job else {}
        if previous_job:
            provider = previous_options.get("provider", legacy_video_provider)
            selected_model = previous_options.get("model")
            selection = previous_job.get("metadata", {}).get("videoModelSelection")
            original = selection or {"requestedProvider": provider, "requestedModel": selected_model}
            if any(
                field in body and body[field] not in (original[key], effective)
                for field, key, effective in (
                    ("provider", "requestedProvider", provider), ("model", "requestedModel", selected_model)
                )
            ):
                raise HTTPException(409, detail="기존 요청 ID의 영상모델은 변경할 수 없습니다.")
            try:
                adapter = manager.adapter_for({"provider": provider, "model": selected_model})
            except VideoError as error:
                raise HTTPException(400, detail=str(error)) from None
        else:
            model_adapters = getattr(manager, "model_adapters", None)
            if model_adapters is None:
                model_adapters = {(name, item.capabilities.model): item for name, item in manager.adapters.items()}
            inherited_resolution = "resolution" in request_defaults["inheritedFields"]
            resolution_hint = None if inherited_resolution else resolution
            requested_provider, requested_model = body.get("provider"), body.get("model")
            default = (manager.default_for(duration=duration, resolution=resolution_hint)
                       if requested_provider is None and requested_model is None else fallback_adapter)
            adapter, selection = resolve_video_model(model_adapters, default, requested_provider, requested_model)
            if (wan_adapter and wan_adapter.configured and adapter is not wan_adapter
                    and not adapter.capabilities.strict_selection):
                unsupported_output = not supports_video_output(
                    adapter.capabilities, duration=duration, resolution=resolution_hint,
                )
                unsupported_region = "region" in body and body["region"] not in adapter.capabilities.regions
                if (unsupported_output or unsupported_region) and supports_video_output(
                    wan_adapter.capabilities, duration=duration,
                    resolution=wan_fallback_resolution(resolution_hint),
                ):
                    adapter = wan_adapter
                    selection["fallbackReason"] = (
                        "model_output_options_unsupported" if unsupported_output else "model_region_unsupported"
                    )
            if inherited_resolution:
                resolution = adapter.capabilities.resolutions[0]
        capabilities = adapter.capabilities
        provider = capabilities.provider
        saved_region = previous_options.get("region")
        region = body.get("region", saved_region or default_region(capabilities))
        if selection and selection.get("fallbackReason"):
            if region not in capabilities.regions:
                region = default_region(capabilities)
            if provider == "wan":
                resolution = wan_fallback_resolution(resolution)
        if not adapter.configured:
            raise HTTPException(503, detail=f"{capabilities.label}의 API 인증이 필요합니다.")
        try:
            resolved_assets = manager.assets.resolve(body.get("assets", []))
            sheet_request = {'category': sheet_selection} if sheet_selection else None
            if sheet_request:
                # A retry of an already accepted request must reuse its registered images.
                if previous_job:
                    previous_selection = previous_job['options'].get('stylesheetSelection') or {}
                    if previous_selection.get('category') != sheet_selection:
                        raise StylesheetError('기존 요청 ID의 디자인시트 선택은 변경할 수 없습니다.', 409)
                    sheet_request = previous_selection
                    saved_ids = previous_job['options'].get('stylesheetAssetIds', [])
                    try:
                        sheet_assets = manager.assets.resolve(saved_ids)
                    except FileNotFoundError:
                        async with stylesheet_router.import_slots:
                            restored = await asyncio.to_thread(
                                stylesheet_router.catalog.import_selection, sheet_selection)
                        if [a['id'] for a in restored] != saved_ids:
                            raise StylesheetError('공용 원본이 변경되어 기존 에셋 연결을 복구할 수 없습니다. 새 요청으로 생성하세요.', 409)
                        sheet_assets = manager.assets.resolve(saved_ids)
                else:
                    if len([a for a in resolved_assets if a['role'] != 'audio']) + len(sheet_selection) > 10:
                        raise StylesheetError('참고 이미지와 디자인시트는 합계 10개까지 추가할 수 있습니다.')
                    async with stylesheet_router.import_slots:
                        sheet_assets = await asyncio.to_thread(
                            stylesheet_router.catalog.import_selection, sheet_selection)
                resolved_assets = manager.assets.resolve(
                    [a['id'] for a in resolved_assets] + [a['id'] for a in sheet_assets])
            # A background, prop or audio selection can supplement the previs cast.
            if resolved_assets and not any(asset['role'] == 'character' for asset in resolved_assets):
                if previous_job:
                    early_cast = [a for a in previous_job['options'].get('assets', []) if a['role'] == 'character']
                else:
                    reference = source_scene_reference(service, source)
                    early_cast = (reference or {}).get('previsCharacterAssets') or []
                if early_cast:
                    resolved_assets = manager.assets.resolve(
                        [a['id'] for a in early_cast] + [a['id'] for a in resolved_assets])
        except StylesheetError as error:
            raise HTTPException(error.status, detail=str(error)) from None
        except AssetError as error:
            raise HTTPException(400, detail=str(error)) from None
        except FileNotFoundError:
            raise HTTPException(
                404, detail="선택한 에셋이 없습니다. 파일을 다시 선택하세요."
            ) from None
        from ..assets.asset_roles import partition_assets
        asset_groups=partition_assets(resolved_assets)
        # Preserve visual image numbering; audio belongs only to the audio path.
        assets = [asset for asset in resolved_assets if asset['role'] != 'audio']
        partial_backgrounds = body.get('partialBackgroundAssetIds')
        if partial_backgrounds is not None:
            background_ids = {asset['id'] for asset in asset_groups['background']}
            if not isinstance(partial_backgrounds, list) or any(
                not isinstance(ident, str) or ident not in background_ids for ident in partial_backgrounds
            ):
                raise HTTPException(400, detail='부분 배경 ID는 선택한 배경 에셋에서 지정하세요.')
            partial_backgrounds = set(partial_backgrounds)
            assets = [{**asset, 'backgroundCoverage': 'partial' if asset['id'] in partial_backgrounds else 'full'}
                      if asset['role'] == 'background' else asset for asset in assets]
        from ..assets.asset_diagnostics import asset_rows, log_asset_event
        log_asset_event('request_assets',requestId=request_id,originalAssetCount=len(assets),
                        registeredAssetCount=len(resolved_assets),assets=asset_rows(assets))
        audio_assets = asset_groups['audio']
        audio_mode = "bgm" if audio_assets else "generated"
        if previous_job and "audioMode" not in previous_job["options"]:
            audio_mode = None
        audio_options = {}
        saved_options = (previous_job or {}).get("options", {})
        if capabilities.direction_provider == "wan" and (not previous_job or "voiceEnabled" in saved_options
                                  or "voiceEnabled" in body or "musicEnabled" in body):
            from .audio_controls import wan_audio_options
            try:
                audio_options = wan_audio_options(body, saved_options, has_music=bool(audio_assets), prompt=prompt)
            except ValueError as error:
                raise HTTPException(400, detail=str(error)) from None
            audio_mode = "bgm" if audio_options["musicEnabled"] else "generated"
        voice_reference = body.get('audioMode', saved_options.get('audioMode')) == 'voice_reference'
        if voice_reference:
            from .adapters.replicate import HAILUO_MODEL, HAPPYWAN_MODEL

            if (capabilities.model not in (HAILUO_MODEL, HAPPYWAN_MODEL) or len(audio_assets) != 1
                    or not audio_options.get('voiceEnabled') or audio_options.get('musicEnabled')
                    or 'voiceClips' in body or 'voiceClips' in saved_options):
                raise HTTPException(400, detail="HappyWan 또는 H3의 음색 참조에는 음원 1개, 음성 켬, 음악 끔 설정이 필요합니다.")
            audio_mode = 'voice_reference'
        if len(audio_assets) > capabilities.reference_audio_limit:
            raise HTTPException(400, detail="선택한 영상모델의 참고 음원 지원 범위를 확인하세요.")
        options = {
            **audio_options,
            "contentFilterEnabled": body.get("contentFilterEnabled", True),
            "prompt": prompt.strip(),
            "duration": duration,
            "resolution": resolution,
            "region": region,
            "allowUnverifiedGuides": body.get('allowUnverifiedGuides', False),
        }
        auto_wardrobe = body.get('autoWardrobe', saved_options.get('autoWardrobe', False))
        if type(auto_wardrobe) is not bool:
            raise HTTPException(400, detail='의상 자동 생성 설정은 켜기 또는 끄기로 지정하세요.')
        if auto_wardrobe:
            options['autoWardrobe'] = True
        from .adapters.replicate import HAPPYWAN_MODEL
        if capabilities.model == HAPPYWAN_MODEL:
            photorealistic = body.get("photorealistic", saved_options.get("photorealistic", True))
            if not isinstance(photorealistic, bool):
                raise HTTPException(400, detail="실사화 설정은 켜기 또는 끄기로 지정하세요.")
            options["photorealistic"] = photorealistic
        if timing_mode:
            options['timingMode'] = timing_mode
            if source_record.get('scenarioDirection'):
                options['scenarioDirection'] = source_record['scenarioDirection']
        if body.get('aspect'):
            options['aspect'] = body['aspect']
        if previous_job is None or "provider" in previous_job["options"]:
            options.update(provider=provider, model=capabilities.model)
        options["chatModel"] = chat_model
        if work_settings:
            options["workSettings"] = work_settings
        options["scenePrompt"] = deduplicate_scenario_echo(manager.scene_prompt(source))
        await prepare_video_usage(service, options, body, source=usage_source, previous_job=previous_job,
                                  settings=work_settings, metadata=work_metadata, request_id=request.state.pipeline_id)
        from ..audio.audio_policy import resolve_audio_mix_mode
        try:
            options['audioMixMode'] = resolve_audio_mix_mode(
                body.get('audioMixMode', (previous_job or {}).get('options', {}).get('audioMixMode')),
                options['prompt'])
        except ValueError as error:
            raise HTTPException(400, detail=str(error)) from None
        reference_scene = source_reference
        requested_mode = body.get("referenceMode", "auto")
        if requested_mode == "auto":
            requested_mode = _default_reference_mode(capabilities)
        include_video = body.get(
            "referenceVideo",
            previous_job["options"].get("referenceVideo", False) if previous_job else True,
        )
        if type(include_video) is not bool:
            raise HTTPException(400, detail="MP4 전달 설정을 확인하세요.")
        mode_aliases = {
            CAMERA_MP4_MODE: "spatial_motion",
            "text_continuity": "spatial",
            "text_endpoints": "spatial",
            "compare_references": "video" if include_video else "images",
            "compare_first_frame": "spatial_motion" if include_video else "spatial",
        }
        if not isinstance(requested_mode, str) or requested_mode not in (
            "auto",
            CAMERA_MP4_MODE,
            "text",
            "images",
            "video",
            "spatial",
            "spatial_motion",
            "text_endpoints",
            "text_continuity",
            "compare_references",
            "compare_first_frame",
        ):
            raise HTTPException(400, detail="참고 입력 방식을 확인하세요.")
        mode = mode_aliases.get(requested_mode, requested_mode)
        user_template = uses_seedance_user_template(
            capabilities, mode, comparison=requested_mode in ("compare_references", "compare_first_frame"),
        )
        if user_template:
            prompt = options["prompt"] = body["prompt"].strip()
        from ..previs.previs_reference import ensure_video_reference, unreliable_mp4_reason
        fallback_reason = None
        actor_reference = body.get("cameraActorReference", (previous_job or {}).get("options", {}).get("cameraActorReference"))
        if actor_reference is not None and (
            actor_reference not in ("floor_contact", "oriented_proxy")
            or user_template or requested_mode != CAMERA_MP4_MODE
            or not (reference_scene or {}).get("sceneDesign")
        ):
            raise HTTPException(400, detail="인물 표식 선택에는 저장된 프리비즈의 카메라·배치 MP4가 필요합니다.")
        if (actor_reference is None and not user_template and mode in ('video', 'spatial_motion') and assets
                and requested_mode not in ('compare_references', 'compare_first_frame')
                and 'images' in capabilities.reference_modes and len(assets) <= capabilities.reference_image_limit):
            fallback_reason = unreliable_mp4_reason(reference_scene)
        if fallback_reason:
            options['previsMp4Excluded'] = fallback_reason
            options['requestedReferenceMode'] = requested_mode
            mode = 'images'
        elif not (previous_job or {}).get('provider_id'):
            try:
                ensure_video_reference(reference_scene)
            except ValueError as error:
                raise HTTPException(409, detail=str(error)) from None
        camera_mp4 = requested_mode == CAMERA_MP4_MODE and not fallback_reason
        if camera_mp4:
            options["cameraMp4Reference"] = True
            if actor_reference is not None:
                options["cameraActorReference"] = actor_reference
        text_endpoints = requested_mode == "text_endpoints"
        if text_endpoints or requested_mode == "text_continuity":
            options["previsTranscript"] = "camera_timeline_v1"
        if requested_mode == "text_continuity":
            options["sceneFlowPolicy"] = FIRST_SCENE_CONTINUITY
        if requested_mode in ("compare_references", "compare_first_frame"):
            async with openai_accounts.scope(account_db):
                if not shortform_text_available(service.config.get("OPENAI_API_KEY")):
                    raise HTTPException(503, detail="캐릭터 비교에 사용할 텍스트 모델 설정을 확인하세요.")
            if not {"character", "background"}.issubset({asset["role"] for asset in assets}):
                raise HTTPException(
                    400, detail="캐릭터 비교에는 캐릭터와 배경 에셋이 각각 필요합니다."
                )
            options["identityComparison"] = "A" if requested_mode == "compare_references" else "B"
            if previous_job is None or "referenceVideo" in previous_job["options"]:
                options["referenceVideo"] = include_video
        if mode == "images" and not capabilities.asset_only_min and not fallback_reason and not {"character", "background"}.issubset(
            {asset["role"] for asset in assets}
        ):
            raise HTTPException(
                400,
                detail="에셋 전용 생성에는 캐릭터와 배경 이미지를 각각 추가하세요. 프리비즈 MP4는 전달하지 않습니다.",
            )
        character_motion = body.get(
            "characterMotion",
            previous_job["options"].get("characterMotion", "reference") if previous_job else "independent",
        )
        if character_motion not in ("independent", "reference"):
            raise HTTPException(400, detail="캐릭터 동작 참조 설정을 확인하세요.")
        if camera_mp4:
            character_motion = "independent"
        if camera_mp4 or previous_job is None or "characterMotion" in previous_job["options"]:
            options["characterMotion"] = character_motion
        explicit_project = body.get("sceneProjectId")
        if explicit_project:
            if not isinstance(explicit_project, str):
                raise HTTPException(400, detail="원본 3D 프로젝트 ID를 확인하세요.")
            explicit_project = explicit_project.strip()
            link = re.fullmatch(r"https://higgsfield\.ai/3d-jutsu/(" + UUID + r")/?", explicit_project)
            if link:
                explicit_project = link[1]
            if not re.fullmatch(UUID, explicit_project):
                raise HTTPException(400, detail="원본 3D 프로젝트 주소 또는 ID를 확인하세요.")
            options["sceneProjectId"] = explicit_project
        elif previous_job and previous_job["options"].get("sceneProjectId"):
            options["sceneProjectId"] = previous_job["options"]["sceneProjectId"]
        from .camera_mp4 import uses_original_reference_mp4
        original_reference = uses_original_reference_mp4(source, reference_scene or {}, options, mode)
        if (not user_template and mode in ("video", "spatial_motion")
                and character_motion == "independent" and not original_reference):
            try:
                project_id = scene_project_id(service, source, options.get("sceneProjectId"))
            except VideoError as error:
                raise HTTPException(422, detail=str(error)) from None
            if previous_job is None:
                options["sceneProjectId"] = project_id
        options["referenceMode"] = mode
        from ..movie_production import movie_clip_context
        studio_context = (saved_options.get("movieProductionContext") if previous_job else
                          await asyncio.to_thread(movie_clip_context, request, manager.root))
        source_context = source_record.get("movieProductionContext") or {}
        if studio_context and any(studio_context.get(key) and source_context.get(key)
                                  and studio_context[key] != source_context[key]
                                  for key in ("projectId", "clipId")):
            raise HTTPException(409, detail="이 프리비즈는 다른 스튜디오 프로젝트 또는 클립에 연결돼 있습니다.")
        context = studio_context or source_context
        if context:
            options["movieProductionContext"] = context
        movie_references = (saved_options.get("movieReferences") or {}) if previous_job else {}
        if studio_context and not previous_job:
            from .movie_references import movie_reference_options

            try:
                movie_references = await asyncio.to_thread(movie_reference_options, manager, studio_context,
                                                           options.get("aspect"))
            except VideoError as error:
                raise HTTPException(409, detail=str(error)) from None
        movie_image_count = len(movie_references)
        if movie_references:
            options["movieReferences"] = movie_references
        opening = body.get("storyboardFrame", saved_options.get("storyboardFrame"))
        if opening is not None:
            from ..movie_storyboard import STORYBOARD_STYLE, storyboard_file

            if (not isinstance(opening, dict) or not {"projectId", "boardId", "index"}.issubset(opening)
                    or mode != "spatial" or body.get("spatialInput", saved_options.get("spatialInput")) != "first_frame"):
                raise HTTPException(400, detail="콘티 첫 프레임은 시작 이미지 모드에서 사용하세요.")
            link = {key: opening[key] for key in ("projectId", "boardId", "index")}
            try:
                _, frame = await asyncio.to_thread(
                    storyboard_file, manager.root, link["projectId"], link["boardId"], link["index"],
                )
            except (OSError, ValueError, TypeError):
                raise HTTPException(409, detail="저장된 콘티 첫 프레임을 확인하지 못했습니다.") from None
            if frame.get("style") == STORYBOARD_STYLE:
                raise HTTPException(400, detail="손그림 콘티는 영상의 첫 프레임으로 고정할 수 없습니다.")
            if context and not previous_job and any(context.get(key) for key in ("cast", "visualStyle", "setting")):
                if frame.get("lookSha256") != context["lookSha256"]:
                    raise HTTPException(409, detail="공용 배역·의상을 반영하려면 이미지 콘티를 다시 생성하세요.")
            if options.get("aspect") and options["aspect"] != frame["aspect"]:
                raise HTTPException(409, detail="콘티와 영상의 화면 비율이 다릅니다. 콘티를 다시 생성하세요.")
            options["aspect"] = frame["aspect"]
            options["storyboardFrame"] = {**link, **frame}
        if voice_reference and mode not in ('video', 'images', 'spatial', 'spatial_motion'):
            raise HTTPException(400, detail="H3 음색 참조에는 이미지 또는 영상 참조가 필요합니다.")
        if mode in ("spatial", "spatial_motion"):
            if opening is None and account_db is None and not service.config.get("OPENAI_API_KEY"):
                raise HTTPException(
                    503,
                    detail="공간 가이드 생성용 OPENAI_API_KEY가 없습니다. 기존 MP4 방식을 선택하세요.",
                )
            spatial_input = (
                "first_frame" if text_endpoints else
                "references" if camera_mp4 or requested_mode == "text_continuity" else
                ("references" if include_video else "first_frame")
                if options.get("identityComparison") == "B"
                else body.get("spatialInput", saved_options.get("spatialInput", capabilities.spatial_inputs[0]))
            )
            if opening is not None and spatial_input != "first_frame":
                raise HTTPException(400, detail="콘티 첫 프레임은 다른 참조 모드와 함께 설정할 수 없습니다.")
            if movie_references and spatial_input != "references":
                raise HTTPException(400, detail="영화 콘티와 연결 프레임을 함께 쓰려면 영상 또는 이미지 참조 방식을 선택하세요.")
            if provider == "wan" and spatial_input == "first_frame" and duration not in WAN_FIRST_FRAME_DURATION:
                raise HTTPException(400, detail="WAN 시작 프레임 방식은 2~30초를 지원합니다.")
            music_reference = audio_options.get("musicEnabled") and not audio_options.get("voiceEnabled")
            if audio_assets and (voice_reference or music_reference or capabilities.direction_provider != "wan" and audio_mode != "bgm") and spatial_input != "references":
                raise HTTPException(400, detail="참고 음원을 쓰려면 시작·종료 이미지 대신 참조 방식으로 바꾸세요.")
            count = body.get("spatialGuideCount", "auto")
            if spatial_input not in capabilities.spatial_inputs or not (
                count == "auto" or type(count) is int and 1 <= count <= 64
            ):
                raise HTTPException(400, detail="공간 가이드 형식과 최대 수를 확인하세요.")
            if not assets and opening is None:
                raise HTTPException(400, detail="공간 가이드에 적용할 에셋을 등록하세요.")
            try:
                count = (
                    1
                    if camera_mp4 or options.get("identityComparison") == "B" or spatial_input == "first_frame"
                    else (
                        2
                        if spatial_input == "first_last"
                        else spatial_guide_budget(
                            len(assets) + movie_image_count,
                            min(3, capabilities.reference_image_limit - len(assets) - movie_image_count)
                            if requested_mode == "text_continuity" and count == "auto" else count,
                            image_limit=capabilities.reference_image_limit
                        )
                    )
                )
            except VideoError as error:
                raise HTTPException(400, detail=str(error)) from None
            try:
                adapter.build_media(
                    mode,
                    spatial_input,
                    [{"url": "asset"}] * (len(assets) + movie_image_count) if spatial_input == "references" else [],
                    [{"url": "guide"} for _ in range(count)],
                    "motion" if mode == "spatial_motion" else None,
                )
            except VideoError as error:
                raise HTTPException(400, detail=str(error)) from None
            options.update(spatialInput=spatial_input, spatialGuideCount=count)
            previous = manager.store.get(request_id)
            if previous is None or "spatialGuideSelection" in previous["options"]:
                options["spatialGuideSelection"] = (
                    previous["options"]["spatialGuideSelection"] if previous else
                    "uniform" if requested_mode == "text_continuity" else "key_scenes_v1"
                )
        excluded = set((context or {}).get("excludedAssetIds", ()))
        if excluded:
            assets = [asset for asset in assets if asset['id'] not in excluded]
            asset_groups = {role: [asset for asset in items if asset['id'] not in excluded]
                            for role, items in asset_groups.items()}
        if movie_references and mode == "text":
            raise HTTPException(400, detail="선택한 영상모델은 영화 콘티 또는 연결 프레임을 참조할 수 없습니다.")
        if SHORTFORM_PHOTO_CHARACTER_LIMIT_ENABLED and not (previous_job or {}).get("provider_id"):
            photo_reference_characters = {
                character_id for asset in assets if (character_id := photo_reference_character_id(asset))
            }
            if len(photo_reference_characters) > 1:
                if not allow_multiple_photo_characters:
                    logger.warning("[실사 캐릭터 제한] 영상 요청 차단 · 요청=%s · 에셋 %d개",
                                   request.state.pipeline_id, len(photo_reference_characters))
                    raise HTTPException(422, detail=PHOTO_REFERENCE_CHARACTER_WARNING)
                logger.info("[실사 캐릭터 제한] 로컬 테스트 허용 · 요청=%s · 에셋 %d개",
                            request.state.pipeline_id, len(photo_reference_characters))
        if (capabilities.max_sequence_duration and duration > capabilities.max_duration
                and mode in ("spatial", "spatial_motion")):
            raise HTTPException(
                400, detail="15초를 넘는 Hailuo 영상에는 MP4 참조 또는 이미지·텍스트 참조를 사용하세요."
            )
        try:
            validate_video_input(
                adapter,
                mode,
                options.get("spatialInput", "references"),
                duration,
                resolution,
                region,
                (
                    len(assets) + movie_image_count
                    if mode in ("images", "video")
                    or options.get("spatialInput", "references") == "references"
                    else 0
                ),
                sequence=True,
            )
        except VideoError as error:
            invalid_options = []
            if resolution not in capabilities.resolutions:
                invalid_options.append("해상도")
            if region not in capabilities.regions:
                invalid_options.append("리전")
            if invalid_options:
                logger.warning(
                    "[video-model] 요청=%s · 설정 불일치=%s · 실행 모델=%s/%s · 해상도=%s · 리전=%s",
                    request.state.pipeline_id, ", ".join(invalid_options), provider, capabilities.model,
                    log_message(resolution), log_message(region),
                )
            raise HTTPException(400, detail=str(error)) from None
        if mode == "text" and (assets or options.get("storyboardFrame") or audio_assets):
            raise HTTPException(400, detail="텍스트 전용 생성에서는 참조 에셋을 해제하세요.")
        if assets:
            options["assets"] = assets
        if sheet_request:
            options['stylesheetSelection'] = sheet_request
            options['stylesheetAssetIds'] = [a['id'] for a in sheet_assets]
        options['assetGroups']={role:[asset['id'] for asset in items] for role,items in asset_groups.items()}
        if audio_assets and (voice_reference or audio_options.get("musicEnabled", True)):
            options["audioAssets"] = audio_assets
        if audio_mode:
            options["audioMode"] = audio_mode
        if "voiceClips" in body or "voiceClips" in saved_options:
            from .audio_first import normalize_voice_clips

            if capabilities.direction_provider != "wan" or mode != "video":
                raise HTTPException(400, detail="화자별 음원 합성은 지원 모델의 MP4 참조 방식에서 사용할 수 있습니다.")
            if body.get("voiceEnabled", True) is not True:
                raise HTTPException(400, detail="화자별 음원을 사용하려면 음성을 켜세요.")
            if options.get("musicEnabled") and len(audio_assets) != 1:
                raise HTTPException(400, detail="화자별 음원에 반주를 섞으려면 반주 에셋을 한 개 선택하세요.")
            try:
                options["voiceClips"] = normalize_voice_clips(
                    body.get("voiceClips", saved_options.get("voiceClips")), duration, manager.assets)
            except AssetError:
                raise HTTPException(404, detail="화자별 음원 에셋을 찾을 수 없습니다.") from None
            except ValueError as error:
                raise HTTPException(400, detail=str(error)) from None
            options["voiceEnabled"] = True
        if account_db is not None:
            options[ACCOUNT_DB_FIELD] = account_db
        inspection_usage = []
        admission_context = {**(work_settings or work_metadata),
                             **{key: options[key] for key in ('usageLogEnabled', 'usageLogOverride')},
                             'db_name': options.get('usageDbName'), 'source_job_id': source.get('jobId')}
        if 'usageMemberId' in options:
            admission_context['usageMemberId'] = options['usageMemberId']
        created = False
        admission_state = 'failed'
        try:
            async with openai_accounts.scope(account_db):
                prompt_filter = await filter_user_prompts(
                    prompt, "" if user_template else options["scenePrompt"],
                    content_filter_enabled=body.get("contentFilterEnabled", True), api_key=service.config.get("OPENAI_API_KEY"),
                    transport=getattr(service, "transport", None),
                    cached=(previous_job or {}).get("metadata",{}).get("promptFilter"),
                    usage_sink=inspection_usage.append,
                )
            initial_metadata = {"ai_usage": inspection_usage}
            if previous_job is None:
                initial_metadata['requestDefaults'] = request_defaults
                initial_metadata['videoModelSelection'] = selection
                initial_metadata["promptFilter"] = prompt_filter
                initial_metadata["sourceIdentity"] = await asyncio.to_thread(
                    bind_source_identity, source, resolved_source.get("path"),
                )
            job, created = manager.store.create(request_id, source, options, initial_metadata=initial_metadata)
            admission_state = 'completed'
        except AccountRoutingError as error:
            raise HTTPException(503, detail=str(error)) from None
        except PromptFilterError as error:
            raise HTTPException(error.status_code, detail=str(error)) from None
        except (ValueError, VideoError) as error:
            raise HTTPException(409, detail=str(error)) from None
        finally:
            if not created:
                record_request_usage(service, inspection_usage, admission_context,
                                     request_id=request.state.pipeline_id,
                                     job_type=MOVIE_CLIP if options.get('movieProductionContext') else VIDEO,
                                     state=admission_state)
        if job["options"].get(ACCOUNT_DB_FIELD) != account_db:
            raise HTTPException(403, detail="기존 영상 작업과 OpenAI 계정이 일치하지 않습니다.")
        if created and selection and selection["fallbackReason"]:
            logger.info(
                "[video-model] job=%s · 기본 모델 적용 · 사유=%s · 요청 모델=%s/%s · 실행=%s/%s · 해상도=%s · 리전=%s",
                job["id"], selection["fallbackReason"], log_message(selection["requestedProvider"]),
                log_message(selection["requestedModel"]), provider, capabilities.model, resolution, region,
            )
        manager.ensure(job)
        logger.info("[요청 %s] [작업 %s] 영상 생성 요청 처리 완료 · 상태 %s",
                    request.state.pipeline_id, job["id"], job["state"])
        return {**manager.public(job), 'requestId': request_id}

    @router.get("/api/video/jobs")
    async def jobs():
        active = manager.store.unfinished()
        rows = active + [row for row in manager.store.recent() if row["state"] in TERMINAL]
        for row in rows:
            manager.ensure(row)
        return {"jobs": [manager.public(row) for row in rows]}

    @router.get("/api/video/jobs/{job_id}/scenario-snapshots/{index}")
    async def scenario_snapshot_image(job_id: str, index: int):
        row = manager.store.get(job_id) if re.fullmatch(UUID, job_id) else None
        snapshot = next((item for item in (row["metadata"].get("scenarioSnapshots") or [])
                         if item["index"] == index), None) if row else None
        if snapshot is None:
            raise HTTPException(404, detail="시나리오 스냅샷을 찾을 수 없습니다.")
        try:
            path = service.archive.path(snapshot["archiveKey"])
        except MediaExpired as error:
            raise HTTPException(410, detail=str(error)) from None
        except (FileNotFoundError, ArchiveError):
            raise HTTPException(404, detail="시나리오 스냅샷을 찾을 수 없습니다.") from None
        return FileResponse(path, media_type="image/png", headers={"cache-control": "no-store"})

    @router.get("/api/video/jobs/{job_id}/guides/{index}")
    async def spatial_guide_image(job_id: str, index: int):
        if not re.fullmatch(UUID, job_id):
            raise HTTPException(404, detail="공간 가이드를 찾을 수 없습니다.")
        row = manager.store.get(job_id)
        guides = (row["metadata"].get("spatialGuides") or {}).get("guides", []) if row else []
        guide = next((item for item in guides if item.get("index") == index), None)
        if guide is None or not re.fullmatch(r"spatial-[0-9]{1,2}\.png", guide.get("name", "")):
            raise HTTPException(404, detail="공간 가이드를 찾을 수 없습니다.")
        try:
            path = service.archive.safe_path(
                (VideoJobPaths(manager.root, job_id).guides / guide["name"]).relative_to(manager.root)
            )
        except ArchiveError:
            raise HTTPException(404, detail="공간 가이드 경로가 올바르지 않습니다.") from None
        if not path.is_file() or path.is_symlink():
            raise HTTPException(404, detail="공간 가이드 이미지가 아직 준비되지 않았습니다.")
        key = f"guide-{job_id}-{path.parent.name}-{path.name}"
        try:
            record = service.archive.track(key, path, created=row["created"], reuse_path=True)
            path = service.archive.path(record["key"])
        except MediaExpired as error:
            raise HTTPException(410, detail=str(error)) from None
        except FileNotFoundError:
            raise HTTPException(
                404, detail="공간 가이드 이미지가 아직 준비되지 않았습니다."
            ) from None
        return FileResponse(path, media_type="image/png", filename=f'guide-{job_id}-{index}.png',
                            content_disposition_type='inline', headers={"cache-control": "no-store"})

    @router.get("/api/video/jobs/{job_id}")
    async def job(job_id: str):
        row = manager.store.get(job_id)
        if row is None:
            raise HTTPException(404, detail="영상 작업이 없습니다.")
        manager.ensure(row)
        return manager.public(row)

    def completed_video_file(job_id):
        if not re.fullmatch(UUID, job_id):
            raise HTTPException(404, detail="완료된 영상이 없습니다.")
        row = manager.store.get(job_id)
        if not row or row["state"] != "completed":
            raise HTTPException(404, detail="완료된 영상이 없습니다.")
        asset = manager.result_asset(row)
        if not asset:
            raise HTTPException(404, detail="저장된 영상이 없습니다.")
        try:
            path = service.archive.path(asset["key"])
        except MediaExpired as error:
            raise HTTPException(410, detail=str(error)) from None
        except FileNotFoundError:
            raise HTTPException(404, detail="저장된 영상이 없습니다.") from None
        return row, path

    @router.get("/api/video/jobs/{job_id}/video")
    async def video(job_id: str, download: bool = False):
        _, path = completed_video_file(job_id)
        return FileResponse(path, media_type="video/mp4", filename=f'video-{job_id}.mp4' if download else None,
                            headers={"cache-control": "no-store"})

    @router.get('/api/video/jobs/{job_id}/gif')
    async def gif(job_id: str, download: bool = True):
        _, source = completed_video_file(job_id)
        filename = preview_gif_name(job_id)
        try:
            path = await gif_exports.get(source, VideoJobPaths(manager.root, job_id).exports, filename)
        except FileNotFoundError:
            raise HTTPException(404, detail='변환할 원본 영상이 없습니다.') from None
        except VideoError as error:
            raise HTTPException(error.status_code or 422, detail=str(error)) from None
        return FileResponse(path, media_type='image/gif', filename=filename if download else None,
                            headers={'cache-control': 'no-store'})

    from fastapi.routing import APIRoute

    for route in list(router.routes):
        if isinstance(route, APIRoute) and route.path.startswith("/api/video/"):
            router.add_api_route(
                route.path.replace("/api/video/", "/api/wan/", 1),
                route.endpoint,
                methods=sorted(route.methods),
                status_code=route.status_code,
                route_class_override=type(route),
            )
    return router
