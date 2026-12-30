"""Upload finalized references and submit once after the persistent submission guard."""
import asyncio
import json
import logging
from .errors import PromptLengthError
from ..policy.aspect import CUSTOM_OUTPUT_ASPECTS
from .output_aspect import prepare_provider_frame, provider_aspect
from ..audio.reference_audio import upload_reference_audio
from ..audio.bgm import upload_music_reference
from .audio_controls import music_drives_lip_sync, wan_audio_control, wan_generates_audio
from .prompts import PROMPT_POLICY_VERSION, verify_delivery_prompt
from ..previs.previs_timeline import bind_source_identity
from .results import LostLease
from .adapters.replicate import HAPPYWAN_MODEL, HAILUO_MODEL, SEEDANCE_26_MODEL, happywan_visual_prompt
from .adapters.replicate_models import PIXVERSE_V7_MODEL
from dataclasses import dataclass
from pathlib import Path
from .models import VideoCapabilities
from ..previs.previs_reference import verify_execution_contract, verify_execution_source, execution_contract_prompt
from ..spatial.camera_reference import source_scene_reference
from .errors import VideoError, VideoGenerationRejected
from .policy import (PREVIS_VIDEO_EDIT_RULES, WAN_CAMERA_ACTION_MP4_USE, WAN_CAMERA_ONLY_MP4_USE,
                     WAN_CONTEXTUAL_MP4_USE, WAN_LEGACY_MP4_STAGING_USE, WAN_MP4_STAGING_USE)
from .camera_mp4 import REFERENCE_CLIP_SECONDS, wan_reference_trace
from .segments import prepare_segments
from .prompt_sections import compress_hailuo_submission, finalize_submission_prompt
from .seedance_assembly import uses_seedance_user_template
from .submission_diagnostics import log_object_delivery, verify_wardrobe_delivery
from .event_delivery import (build_event_delivery, check_event_speech, dialogue_gap_rule,
                             dialogue_gaps, is_event_job, verify_event_delivery)

@dataclass(frozen=True)
class SubmissionInputs:
    """Prepared scene/media facts passed unchanged to the paid submission boundary."""
    prepared: dict
    model_reference: Path
    sends_video: bool
    comparison: str | None
    mode: str
    spatial: bool
    spatial_input: str
    separated: bool
    asset_files: list[dict]
    bundle: dict | None
    guide_directory: Path
    capabilities: VideoCapabilities
    generation_prompt: str
    scene_prompt: str
    metadata: dict


def _audio_reference_prompt_suffix(options, event_mode, has_audio):
    if not has_audio:
        return ''
    if options.get('audioMode') == 'voice_reference':
        from .audio_controls import VOICE_TIMBRE_REFERENCE

        return '\n\n' + VOICE_TIMBRE_REFERENCE
    if event_mode and options.get('audioAssets') and not (
            options.get('musicEnabled') or options.get('voiceClips') or options.get('audioMode') == 'bgm'):
        return '\n\nUse the supplied voice audio as timbre guidance. Keep the assigned cue speakers.'
    return ''


def _fit_hailuo_prompt(prompt, audio_suffix, options, capabilities, event_mode,
                       direction, metadata, job_id, update):
    silence = ''
    if event_mode and direction.get('diagnostics', {}).get('scenePlanSpeech') == 'cues_only':
        rule = dialogue_gap_rule(dialogue_gaps(direction.get('dialogueAudioWindows'), 0, options['duration']))
        if rule and rule not in prompt:
            silence = '\n' + rule
    reserved = len(silence) + len(audio_suffix)
    before = len(prompt) + len(audio_suffix)
    submitted_prompt, lengths = compress_hailuo_submission(
        prompt, limit=capabilities.prompt_limit-reserved, verified_sections=direction.get('sections'),
        authored_prompt='\n'.join(filter(None, (options.get('prompt'), options.get('scenePrompt')))),
        has_spoken_cues=any(cue.get('text') and cue.get('mode', 'speech') == 'speech'
                            for cue in direction.get('vocalCueContract', ())),
    )
    lengths = [length + reserved for length in lengths]
    attempts, after = len(lengths), len(submitted_prompt) + reserved
    metadata['hailuoPromptCompression'] = {
        'attempts': attempts, 'beforeCharacters': before, 'afterCharacters': after,
        'charactersByAttempt': lengths, 'limit': capabilities.prompt_limit,
    }
    if attempts:
        logging.getLogger('uvicorn.error').info(
            '[hailuo-prompt] 작업 %s · 압축 %d회 · %s자 · 한도 %d자',
            job_id, attempts, ' → '.join(map(str, (before, *lengths))), capabilities.prompt_limit,
        )
    elif after < before:
        logging.getLogger('uvicorn.error').info(
            '[hailuo-prompt] 작업 %s · 제출문 정리 · %d → %d자 · 한도 %d자',
            job_id, before, after, capabilities.prompt_limit,
        )
    if after > capabilities.prompt_limit:
        update(metadata=metadata)
        raise VideoGenerationRejected(
            f'Hailuo 03 프롬프트 {attempts}회 압축 후 {after}자 · 한도 {capabilities.prompt_limit}자'
        )
    return submitted_prompt, silence


async def submit_prepared(self, job, owner, reference, update, inputs):
    job_id, options, metadata = job["id"], job["options"], inputs.metadata
    client = self.adapter_for(options)
    prepared = inputs.prepared
    model_reference = inputs.model_reference
    sends_video = inputs.sends_video
    comparison = inputs.comparison
    mode = inputs.mode
    spatial = inputs.spatial
    spatial_input = inputs.spatial_input
    separated = inputs.separated
    asset_files = inputs.asset_files
    bundle = inputs.bundle
    guide_directory = inputs.guide_directory
    capabilities = inputs.capabilities
    generation_prompt = inputs.generation_prompt
    scene_prompt = inputs.scene_prompt
    if (capabilities.direction_provider == 'wan' and options.get('referenceMode') == 'spatial'
            and options.get('spatialInput') == 'first_frame'
            and (mode != 'spatial' or not spatial or spatial_input != 'first_frame' or sends_video)):
        raise VideoError('시작 이미지와 텍스트를 선택한 작업은 다른 참조 방식으로 제출할 수 없습니다.')
    user_template = uses_seedance_user_template(capabilities, mode, comparison=comparison)
    event_mode = not comparison and is_event_job(options, capabilities.provider)
    template_prompt = options['prompt'] if user_template else None
    if event_mode and user_template:
        template_prompt = build_event_delivery(
            options, metadata.get('executionContract'), provider=capabilities.provider, mode=mode,
            assets=asset_files, cast=(metadata.get('characterDirection') or {}).get('cast', ()),
            asset_bindings=metadata.get('executionAssetBindings', ()),
            presentation=metadata.get('promptFilter', {}).get('generationRules', ''),
            text_requirements=(metadata.get('deliveryDirection') or {}).get('textRequirements', ()),
            automatic_wardrobe=(metadata.get('automaticWardrobe') or {}).get('defaults'),
        )['prompt']
    if user_template and (
        not sends_video or model_reference != reference or spatial or bundle is not None
        or prepared["prompt"] != template_prompt
        or [asset["id"] for asset in asset_files] != [asset["id"] for asset in options.get("assets", [])]
    ):
        raise VideoError("Seedance 사용자 템플릿 또는 선택한 참조 자료가 제출 입력과 다릅니다.")
    contract = None if user_template and not event_mode else metadata.get('executionContract')
    direction = {} if user_template and not event_mode else metadata.get('deliveryDirection') or {}
    requested_reference_use = direction.get('requestedReferenceUse')
    scoped_wan = requested_reference_use in (
        WAN_LEGACY_MP4_STAGING_USE, WAN_CAMERA_ONLY_MP4_USE, WAN_CAMERA_ACTION_MP4_USE,
        WAN_CONTEXTUAL_MP4_USE, WAN_MP4_STAGING_USE,
    )
    if sends_video and capabilities.direction_provider == 'wan' and (not separated or model_reference == reference):
        raise VideoError('모델에 전달할 카메라·배치 전용 MP4가 준비되지 않았습니다.')
    if scoped_wan:
        allowed_mode = mode == 'video' or (
            requested_reference_use == WAN_MP4_STAGING_USE
            and mode == 'spatial_motion' and spatial_input == 'references'
        )
        if (not contract or capabilities.direction_provider != 'wan' or not allowed_mode or not sends_video
                or (requested_reference_use != WAN_MP4_STAGING_USE and not asset_files)):
            raise VideoError('카메라·공간 참조 정책에 필요한 참조 영상 또는 에셋을 확인하세요.')
    if contract:
        try:
            verify_execution_contract(contract)
            verify_execution_source(contract, source_scene_reference(self.service, job['source']) or {}, metadata['sourceIdentity'])
            fixed = execution_contract_prompt(contract, options['duration']) if not metadata.get('deliveryDirection') else None
            # Accept the exact previous serialization for already-prepared jobs;
            # both variants decode to the same hash-pinned execution facts.
            if metadata.get('deliveryDirection'):
                direction = metadata['deliveryDirection']
                if (direction.get('budgetProjection') or {}).get('mp4Observations') and (
                    not sends_video or mode != 'video' or model_reference != reference
                    or options['duration'] != contract['duration']
                ):
                    raise ValueError('MP4에 맡긴 연출 정보를 검증할 원본 영상이 제출 입력과 일치하지 않습니다.')
                verify_delivery_prompt(contract,direction,prepared['prompt'])
            else:
                variants = {fixed, execution_contract_prompt(contract, options['duration'], compact=False),
                            execution_contract_prompt(contract, options['duration'], record_tables=False)}
                if sum(prepared['prompt'].count(value) for value in variants) != 1:
                    raise ValueError('최종 입력의 확정 연출 정보가 누락·변경 또는 중복됐습니다.')
        except ValueError as error:
            raise VideoError(str(error)) from None
    camera_fallback = not sends_video and metadata.get('cameraReferenceFallback')
    fallback = None if user_template else metadata.get('previsConflictFallback')
    if fallback and ((mode != fallback['usedInput'] and not camera_fallback) or spatial or sends_video != (mode == 'video')
                     or not asset_files or (bundle or {}).get('guides')):
        raise VideoError('시작 구도 충돌로 제외한 가이드를 제출할 수 없습니다.')
    character_selection = {} if user_template else metadata.get('characterReferenceDelivery') or {}
    if character_selection.get('action') == 'use_references':
        expected = character_selection.get('referenceImages', [])
        if (not spatial or mode != 'spatial' or spatial_input != 'references' or sends_video
                or [r.get('assetId') for r in expected] != [a.get('id') for a in asset_files]
                or [r.get('imageIndex') for r in expected] != list(range(1, len(asset_files)+1))
                or character_selection.get('openingGuideImageIndex') != len(asset_files)+1
                or not bundle or len(bundle.get('guides', [])) != 1
                or bundle['guides'][0].get('time') != 0):
            raise VideoError('캐릭터 참조 이미지와 확정된 전달 순서가 달라 제출을 중단했습니다.')
    if event_mode:
        metadata['voiceContractValidation'] = verify_event_delivery(contract, direction, prepared['prompt'])
    elif user_template:
        metadata['voiceContractValidation'] = {'status': 'not_assessed', 'reason': 'seedance_user_template'}
    else:
        from ..audio.character_voice import verify_vocal_submission, VoiceContractError
        try:
            metadata['voiceContractValidation']=verify_vocal_submission(
                metadata,prepared['prompt'],duration=options['duration'])
        except VoiceContractError as error:
            metadata['voiceContractValidation']={'status':'blocked','stage':'submission_boundary',
                'issues':error.issues,'scenePreserved':True,'outputAudio':'not_assessed'}
            update(metadata=metadata)
            raise VideoError(str(error)) from error
        metadata['voiceProviderControl']={
            'internalReference':'CAST text reference, not a provider voice ID',
            'providerVoiceIdSupported':getattr(capabilities,'voice_id_support',False),
            'referenceAudioSupport':getattr(capabilities,'audio_reference_control','none'),
            'outputVoiceIdentity':'not_guaranteed_not_assessed'}
    if capabilities.provider == "wan":
        metadata["wanAudioControl"] = (
            wan_audio_control(options, metadata) if not comparison or options.get("voiceClips") else
            "audio_disabled" if options.get("voiceEnabled") is False else "native_audio"
        )
    segmented = (capabilities.provider == "wan" and (
        (mode == "video" and sends_video
         and max(options["duration"], metadata.get("duration") or 0) > REFERENCE_CLIP_SECONDS)
        or (camera_fallback and options["duration"] > REFERENCE_CLIP_SECONDS)
    ))
    if capabilities.max_sequence_duration and options["duration"] > capabilities.max_duration:
        if spatial:
            raise VideoError("15초를 넘는 Hailuo 영상에는 MP4 참조 또는 이미지·텍스트 참조를 사용하세요.")
        segmented = True
    movie_references = options.get("movieReferences") or {}
    movie_image_start, movie_images, movie_suffix = 0, [], ""
    movie_appearance, movie_context = [], {}
    if movie_references:
        from .movie_references import (movie_continuity_appearance, movie_continuity_context, movie_reference_prompt,
                                       prepare_movie_reference_images)

        if segmented or mode == "text" or spatial and spatial_input != "references":
            raise VideoError("이 영상 입력 방식은 영화 콘티와 연결 프레임을 함께 전달할 수 없습니다.")
        movie_image_start = len(asset_files) + (len(bundle["guides"]) if spatial else 0)
        required_image_count = movie_image_start + len(movie_references)
        if required_image_count > capabilities.reference_image_limit:
            raise VideoError("콘티와 직전 영상 프레임을 포함한 참조 이미지 수가 모델 한도를 초과합니다.")
        movie_images = await asyncio.to_thread(
            prepare_movie_reference_images, self, movie_references, guide_directory / "movie-references",
            capabilities.image_min_side, include_previous_look=required_image_count < capabilities.reference_image_limit,
        )
        if previous := movie_references.get("previousEnd"):
            movie_appearance = movie_continuity_appearance(self.store, previous, metadata, direction)
            movie_context = movie_continuity_context(self.store, previous, options.get("movieProductionContext") or {})
        movie_suffix = movie_reference_prompt(movie_image_start, movie_images, movie_appearance, movie_context)
    assembly_limit = capabilities.assembly_prompt_limit
    budget_prompt = prepared["prompt"]
    if event_mode and capabilities.provider == 'wan' and not segmented:
        from .wan_scene_plan import compact_wan_scene_plan

        budget_prompt = compact_wan_scene_plan(budget_prompt)
    hailuo_budget = capabilities.prompt_profile == 'hailuo-03'
    check_assembly_length = not hailuo_budget and not (segmented and event_mode)
    if not budget_prompt.strip() or (check_assembly_length and len(budget_prompt) > assembly_limit):
        raise PromptLengthError(f"통합 프롬프트는 선택 모델 기준 {assembly_limit}자 이하여야 합니다.")
    hailuo_prompt = None
    if hailuo_budget and not segmented:
        prompt, metadata['promptCleanup'] = finalize_submission_prompt(
            prepared['prompt'], direction.get('vocalCueContract', ()), user_template=user_template or event_mode,
            wan_single=capabilities.direction_provider == 'wan' and bool(direction),
            preserve_context=bool((metadata.get('vocalOverlap') or {}).get('unresolved')),
        )
        audio_expected = bool(options.get('voiceClips') or options.get('audioAssets'))
        audio_suffix = _audio_reference_prompt_suffix(options, event_mode, audio_expected) + movie_suffix
        hailuo_prompt = _fit_hailuo_prompt(
            prompt, audio_suffix, options, capabilities, event_mode, direction, metadata, job_id, update)
    if self.service.config.get('PREVIS_STORAGE_MODE') == 'server':
        from ..usage.video_create_log_images import publish_video_log_guide

        await asyncio.to_thread(
            publish_video_log_guide, job, metadata, config=self.service.config, archive=self.service.archive,
        )
    voice_master = None
    if options.get("voiceClips"):
        from .audio_first import prepare_voice_master

        if segmented or not (sends_video or camera_fallback) or not contract or not metadata.get("deliveryDirection"):
            raise VideoError("화자별 음원 합성에는 분할하지 않는 MP4와 확정 발화 계약이 필요합니다.")
        try:
            voice_master, metadata["voiceMaster"] = await prepare_voice_master(
                reference.parent, options["duration"], self.assets, options,
                metadata["deliveryDirection"]["vocalCueContract"],
            )
        except ValueError as error:
            raise VideoError(str(error)) from None
    ratio = provider_aspect(options.get('aspect'), capabilities, mode) or "adaptive"
    crop_output = options.get('aspect') in CUSTOM_OUTPUT_ASPECTS
    if crop_output:
        metadata['providerAspectRatio'] = ratio
    if (
        not options.get('aspect')
        and (capabilities.require_concrete_ratio or segmented or comparison
             or mode in ("images", "text") or spatial and spatial_input == "references")
        and metadata.get("width")
        and metadata.get("height")
    ):
        ratios = {
            "21:9": 21 / 9,
            "16:9": 16 / 9,
            "4:3": 4 / 3,
            "1:1": 1,
            "3:4": 3 / 4,
            "9:16": 9 / 16,
        }
        ratio = min(
            ratios, key=lambda key: abs(ratios[key] - metadata["width"] / metadata["height"])
        )
    if segmented:
        if not contract or not metadata.get("deliveryDirection"):
            raise VideoError("긴 프리비즈 MP4를 나눠 전달하려면 저장된 프리비즈 실행 및 대사 정보가 필요합니다.")
        await asyncio.to_thread(bind_source_identity, job["source"], reference, metadata["sourceIdentity"])
        metadata["referenceDelivery"] = client.reference_delivery(
            mode, spatial_input, has_video=sends_video, guide_count=0)
        metadata["referenceDelivery"]["segmentSourceKind"] = "camera_staging" if sends_video else None
        if camera_fallback:
            metadata["referenceDelivery"]["videoExclusionReason"] = camera_fallback["reason"]
        if requested_reference_use:
            metadata["referenceDelivery"]["requestedUse"] = requested_reference_use
        if requested_reference_use == WAN_MP4_STAGING_USE:
            metadata["referenceDelivery"]["referencePolicyVersion"] = metadata["deliveryDirection"].get("referencePolicyVersion", 1)
        return await prepare_segments(self, job, update, inputs, ratio)
    reference_url = await client.upload(model_reference, options["region"]) if sends_video else None
    reference_images = []
    image_assets = asset_files if not spatial or spatial_input == "references" else []
    for current in image_assets:
        path = current["path"]
        media_type = current.get("mediaType", "image/jpeg")
        if crop_output and mode == 'images' and capabilities.spatial_inputs == ('first_frame',):
            adjusted = await asyncio.to_thread(prepare_provider_frame, path, reference.parent, ratio, capabilities)
            if adjusted != path:
                path, media_type = adjusted, 'image/png'
        url = await client.upload(path, options["region"], media_type=media_type)
        reference_images.append({"url": url, "role": current["role"]})
    guide_frames = []
    if spatial:
        for guide in bundle["guides"]:
            path = guide_directory / guide["name"]
            if crop_output and spatial_input in ('first_frame', 'first_last'):
                path = await asyncio.to_thread(prepare_provider_frame, path, reference.parent, ratio, capabilities)
            url = await client.upload(path, options["region"], media_type="image/png")
            guide_frames.append({"url": url, "time": guide["time"]})
    for image in movie_images:
        url = await client.upload(image["path"], options["region"], media_type="image/png")
        if spatial:
            guide_frames.append({"url": url, "time": 0.0})
        else:
            reference_images.append({"url": url, "role": "layout"})
    reference_audio = []
    if voice_master is not None:
        reference_audio = [await client.upload(voice_master, options["region"], media_type="audio/wav")]
    elif capabilities.direction_provider == "wan" and music_drives_lip_sync(options):
        reference_audio = await upload_music_reference(
            client, self.assets, options, end=options["duration"])
    elif not user_template and options.get("audioMode") != "bgm":
        reference_audio = await upload_reference_audio(
            client, self.assets, options.get("audioAssets", []), options["region"]
        )
    media_types = ([item['type'] for item in client.build_media(
        mode, spatial_input, reference_images, guide_frames, reference_url)]
        if mode in ('spatial', 'spatial_motion') else
        ['reference_video'] * int(sends_video)
        + ['first_frame' if mode == 'images' and capabilities.spatial_inputs == ('first_frame',)
           else 'reference_image'] * len(reference_images))
    media_types += ['reference_audio'] * len(reference_audio)
    if options.get("storyboardFrame") and media_types != ["first_frame"]:
        raise VideoError("콘티에서 선택한 이미지는 첫 프레임 한 장으로 제출해야 합니다.")
    if hasattr(client, 'validate_media_types'):
        client.validate_media_types(media_types)
    delivery = (client.reference_delivery(mode, spatial_input,
                has_video='reference_video' in media_types, guide_count=len(guide_frames))
                if hasattr(client, 'reference_delivery') else
                {'referenceVideoSent': 'reference_video' in media_types, 'controlGuarantee': 'unverified'})
    delivery.update(mediaTypes=media_types, payloadStatus='prepared',
                    contractSha256=contract['sha256'] if contract else None,
                    sourceSha256=metadata['sourceIdentity'].get('sha256'),
                    referenceVideoKind='camera_staging' if separated else 'original' if sends_video else None,
                    imageCount=sum(t in ('reference_image','first_frame','last_frame') for t in media_types),
                    startingImageCount=media_types.count('first_frame'))
    if movie_images:
        delivery["movieReferences"] = [
            {key: value for key, value in {**image, "imageIndex": index}.items() if key != "path"}
            for index, image in enumerate(movie_images, movie_image_start + 1)
        ]
    if movie_appearance:
        delivery["movieAppearance"] = movie_appearance
        delivery["movieWardrobe"] = [{"objectId": row["objectId"], "clothing": row["clothing"]}
                                    for row in movie_appearance if "clothing" in row]
    if movie_context:
        delivery["movieContinuityContext"] = movie_context
    if camera_fallback:
        delivery['videoExclusionReason'] = camera_fallback['reason']
    if capabilities.provider == 'replicate_video' and image_assets:
        delivery['imageAssets'] = [
            {'assetId': asset.get('id'),
             'stylesheetId': (asset.get('stylesheet') or {}).get('id'),
             'sourceSha256': asset.get('sourceSha256') or asset.get('sha256')}
            for asset in image_assets
        ]
    if scoped_wan:
        delivery['requestedUse'] = requested_reference_use
        if requested_reference_use == WAN_MP4_STAGING_USE:
            delivery['referencePolicyVersion'] = metadata['deliveryDirection'].get('referencePolicyVersion', 1)
    else:
        delivery['requestedUse'] = ('structure_preserving_video_edit' if contract and delivery['referenceVideoSent']
                                    and getattr(client,'supports_reference_edit',False)
                                    and PREVIS_VIDEO_EDIT_RULES in prepared['prompt'] else 'generative_reference')
    delivery['providerInterpretation'] = 'not_independently_verified'
    if character_selection.get('action') == 'use_references':
        delivery.update(characterReferences=character_selection['referenceImages'],
            effectiveSpatialInput=spatial_input, firstFrameGuaranteed=False,
            openingGuideImageIndex=character_selection['openingGuideImageIndex'],
            characterReferenceReason=character_selection['reason'])

    if capabilities.model == HAILUO_MODEL and delivery['referenceVideoSent']:
        from .media import inspect_video

        measured_reference = await asyncio.to_thread(inspect_video, model_reference)
        delivery['referenceVideoDurationSeconds'] = measured_reference['duration']
    if delivery['referenceVideoSent']:
        delivery['modelReferenceSha256'] = (metadata['sourceIdentity'].get('sha256') if model_reference == reference else
            (await asyncio.to_thread(bind_source_identity, job['source'], model_reference))['sha256'])
    metadata['referenceDelivery'] = delivery
    audio_suffix = _audio_reference_prompt_suffix(options, event_mode, bool(reference_audio)) + movie_suffix
    if hailuo_prompt is None:
        submitted_prompt, metadata['promptCleanup'] = finalize_submission_prompt(
            prepared['prompt'], direction.get('vocalCueContract', ()), user_template=user_template or event_mode,
            wan_single=capabilities.direction_provider == 'wan' and bool(direction),
            preserve_context=bool((metadata.get('vocalOverlap') or {}).get('unresolved')),
        )
        submitted_prompt += audio_suffix
    else:
        submitted_prompt, silence = hailuo_prompt
        submitted_prompt += audio_suffix + silence
        metadata['hailuoPromptCompression']['afterCharacters'] = len(submitted_prompt)
    if crop_output and mode == 'text' and capabilities.model == 'minimax/hailuo-02':
        framing = f'\nFrame the action centrally for a {options["aspect"]} center crop.'
        if len(submitted_prompt) + len(framing) <= capabilities.prompt_limit:
            submitted_prompt += framing
    if capabilities.model == HAPPYWAN_MODEL:
        submitted_prompt = happywan_visual_prompt(
            submitted_prompt, capabilities.prompt_limit, enabled=options.get("photorealistic", True))
        if 'promptBudget' in metadata:
            metadata['promptBudget']['final'] = len(submitted_prompt)
    if prepare_prompt := getattr(client, "prepare_prompt", None):
        submitted_prompt = prepare_prompt(
            submitted_prompt, image_count=delivery["imageCount"],
            video_count=media_types.count("reference_video"), audio_count=len(reference_audio),
            generate_audio=wan_generates_audio(wan_audio_control(options, metadata)),
        )
        if len(submitted_prompt) > capabilities.prompt_limit:
            raise PromptLengthError("최종 제출 프롬프트가 선택한 모델의 서비스 입력 한도를 초과했습니다.")
        if "promptBudget" in metadata:
            metadata["promptBudget"]["final"] = len(submitted_prompt)
    if options.get('audioMode') == 'voice_reference' and reference_audio:
        delivery['voiceReference'] = {'purpose': 'timbre', 'audioIndex': 1}
        asset = options['audioAssets'][0]
        if asset.get('voiceAssetId'):
            delivery['voiceReference'].update(voiceAssetId=asset['voiceAssetId'], version=asset['voiceVersion'])
    if capabilities.provider == 'wan':
        from .wan_boundary import review_boundary
        submitted_prompt, metadata['wanBoundaryReview'] = await review_boundary(
            self, job, metadata, submitted_prompt, image_assets, media_types, capabilities.prompt_limit,
            guide_bundle=bundle,
            guides=[guide_directory / guide['name'] for guide in (bundle or {}).get('guides', [])]
                   if guide_frames and spatial_input == 'references' else [],
            checkpoint=lambda: update(metadata=metadata))
        if event_mode and 'promptBudget' in metadata:
            metadata['promptBudget']['final'] = len(submitted_prompt)
    elif event_mode:
        try:
            check_event_speech(direction['prompt'], submitted_prompt)
        except ValueError as error:
            raise VideoError(f'최종 제출 발화 검증 실패 · {error}') from error
    if not spatial or spatial_input == 'references':
        verify_wardrobe_delivery(direction, submitted_prompt, image_assets)
    if movie_suffix and not all(line in submitted_prompt for line in movie_suffix.strip().splitlines()):
        raise VideoError("최종 제출문에 영화 콘티, 연결 프레임 또는 확정 의상 지시가 누락됐습니다.")
    if movie_suffix and len(submitted_prompt) > capabilities.prompt_limit:
        raise PromptLengthError("연결 프레임과 의상 지시를 포함한 프롬프트가 모델의 입력 한도를 초과했습니다.")
    if event_mode:
        delivery['voiceSource'] = ('audio_reference' if reference_audio and (
                                   voice_master or options.get('audioMode') == 'voice_reference'
                                   or options.get('audioAssets') and not options.get('musicEnabled'))
                                   else 'text_profile' if any(row.get('voice', {}).get('description')
                                                               or row.get('voice', {}).get('voice_description')
                                                               for row in direction.get('eventVoiceCast', ()))
                                   else 'no_voice_profile')
    if not user_template:
        from ..audio.voice_diagnostics import record_voice_trace
        record_voice_trace(job_id,options,metadata,submitted_prompt,stage='submission_boundary',media_types=media_types)
    if direction:
        metadata['deliveryDiagnostics']={**metadata.get('deliveryDiagnostics',{}),
            'actualMedia':{'payloadStatus':'prepared','types':media_types,'referenceVideoSent':delivery['referenceVideoSent'],
                           'imageCount':delivery['imageCount'],'startingImageCount':delivery['startingImageCount']}}
        logging.getLogger('uvicorn.error').debug('[video-delivery-media] job=%s media=%s',job_id,
            json.dumps(metadata['deliveryDiagnostics']['actualMedia'],ensure_ascii=False))
    metadata.update({
        "submittedPrompt": submitted_prompt,
        "referenceMode": mode,
        "referenceVideoSent": delivery['referenceVideoSent'],
        "referenceVideoKind": "camera_staging" if separated else "original" if sends_video else None,
        "outputRatio": ratio,
        "spatialInput": spatial_input if spatial else None,
        "inputMediaTypes": media_types,
        "promptPolicyVersion": PROMPT_POLICY_VERSION,
        "promptExtend": capabilities.prompt_extend,
    })
    from ..previs.event_trace import submission_trace
    if event_trace := submission_trace(source_scene_reference(self.service, job['source']) or {},
                                       submitted_prompt, model=capabilities.model, before=prepared['prompt'],
                                       source_job_id=job['source'].get('jobId')):
        metadata['requiredEventTrace'] = event_trace
        unresolved = sum(row['submission']['status'] == 'unverified' for row in event_trace['events'])
        logging.getLogger('uvicorn.error').info(
            '[video-event-trace] 작업 %s · 프리비즈 %s · 필수 사건 %d건 · 제출문 근거 미확인 %d건',
            job_id, event_trace['sourceJobId'], len(event_trace['events']), unresolved)
    else:
        metadata.pop('requiredEventTrace', None)
    update(metadata=metadata)
    await asyncio.to_thread(bind_source_identity, job["source"], reference, metadata["sourceIdentity"])
    if contract:
        try:
            verify_execution_source(contract, source_scene_reference(self.service, job['source']) or {}, metadata['sourceIdentity'])
            if metadata.get('deliveryDirection'):
                verify_delivery_prompt(contract,metadata['deliveryDirection'],prepared['prompt'])
        except ValueError as error:
            raise VideoError(str(error)) from None
    # Commit this phase before the paid video request. A crash here must not resubmit.
    if not self.store.begin_submission(job_id, owner):
        raise LostLease()
    extra = (
        {"guide_frames": guide_frames, "spatial_input": spatial_input}
        if mode in ("spatial", "spatial_motion")
        else {}
    )
    if reference_audio:
        extra["reference_audio"] = reference_audio
    if capabilities.provider == "wan":
        extra["generate_audio"] = wan_generates_audio(metadata["wanAudioControl"])
    elif capabilities.native_audio_switch or capabilities.model in (HAPPYWAN_MODEL, SEEDANCE_26_MODEL, PIXVERSE_V7_MODEL):
        extra["generate_audio"] = wan_generates_audio(wan_audio_control(options, metadata))
    if user_template:
        logging.getLogger("uvicorn.error").info(
            "[작업 %s] Seedance 사용자 템플릿 · %d/%d자 · MP4 1개 · 이미지 %d장",
            job_id, len(submitted_prompt), capabilities.prompt_limit, delivery["imageCount"],
        )
    elif capabilities.prompt_profile == "seedance-v2":
        projection = direction.get("budgetProjection") or {}
        if projection.get("profile") == capabilities.prompt_profile:
            logging.getLogger("uvicorn.error").info(
                "[작업 %s] Seedance 전용 모듈 재조립 · 버전 %s · 프롬프트 %d/%d자 · 영상 %d · 이미지 %d · 음원 %d",
                job_id, projection.get("revision", 1), len(submitted_prompt), capabilities.prompt_limit,
                media_types.count("reference_video"), delivery["imageCount"], media_types.count("reference_audio"),
            )
    wan_reference_video = capabilities.provider == "wan" and delivery["referenceVideoSent"]
    if capabilities.provider == "wan":
        guide_as_reference = bool(guide_frames and spatial_input == "references")
        wan_reference_trace(
            job_id, job["source"],
            image_count=media_types.count("reference_image"), first_frame_count=delivery["startingImageCount"],
            has_video=delivery["referenceVideoSent"],
            guide_image_index=len(reference_images) + 1 if guide_as_reference else None,
            guide_status=bundle["guides"][0].get("status") if guide_as_reference else None,
        )
    log_object_delivery(job_id, capabilities.provider, capabilities.model, submitted_prompt, metadata, image_assets,
                        native_audio=extra.get("generate_audio", True), reference_audio_count=len(reference_audio))
    task_id = await client.submit(
        reference_url,
        generation_prompt,
        options["duration"],
        options["resolution"],
        options["region"],
        reference_images=reference_images,
        scene_prompt=scene_prompt,
        reference_mode=mode,
        ratio=ratio,
        final_prompt=submitted_prompt,
        **extra,
    )
    if event_trace:
        event_trace.update(status='accepted', providerTaskId=task_id)
    delivery['payloadStatus'] = 'accepted'
    delivery['acceptedTaskId'] = task_id
    if direction:
        metadata['deliveryDiagnostics']['actualMedia']['payloadStatus']='accepted'
    update(provider_id=task_id, state="running", message="영상 생성 중입니다.", metadata={**metadata, 'referenceDelivery': delivery})
    if wan_reference_video:
        logging.getLogger("uvicorn.error").info("[wan-reference] 작업 %s · 접수 완료\n  WAN 작업 %s", job_id, task_id)
    job = self.store.get(job_id)
    return job
