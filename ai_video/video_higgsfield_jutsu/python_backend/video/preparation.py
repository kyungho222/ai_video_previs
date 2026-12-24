"""Resolve previs execution, assets, audio and final prompt before provider submission."""
import asyncio
import json
import logging
import re
import shutil
from ..spatial.spatial_guides import (
    GuideError,
    SpatialGuideBuilder,
    spatial_prompt_context,
    scene_text_without_asset_indices,
    bind_spatial_prompt,
    prepare_asset_parts,
)
from .errors import MAX_REFERENCE_BYTES, VideoError, PromptLengthError
from .policy import (PREVIS_VIDEO_EDIT_RULES, MOTION_RULES, INDEPENDENT_REACTION_RULES,
                     CONTINUITY_RULES, SPEECH_LANGUAGE_RULES)
from .camera_mp4 import (
    CAMERA_MP4_RULE, REFERENCE_CLIP_SECONDS, inspect_camera_mp4, supports_video_edit,
    uses_camera_staging, uses_original_reference_mp4,
)
from .media import inspect_video
from ..audio.bgm import VOICE_ONLY
from ..audio.character_voice import vocal_overlap_contract
from ..audio.audio_policy import execution_speaker_cast, scene_text_requirements, visual_text_instructions
from .audio_controls import music_drives_lip_sync, video_audio_rule
from ..audio.voice_diagnostics import build_voice_diagnostics
from ..scene.scene_flow import FIRST_SCENE_CONTINUITY, SCENE_FLOW_RULES
from ..policy.creative_policy import KOREAN_ATMOSPHERE_RULE
from .prompts import (
    PROMPT_POLICY_VERSION,
    PREVIS_RULES,
    CAMERA_GUIDE_RULES,
    optimize_video_prompt,
    reference_prompt_overhead,
    fit_video_prompt,
    build_delivery_prompt,
    verify_delivery_prompt,
    build_reference_prompt,
    mapped_asset_image_matches,
)
from ..spatial.camera_reference import (
    prepare_camera_reference, scene_project_id, source_scene_reference, unbound_camera_reference_ids,
)
from ..storage.media_archive import ArchiveError
from ..scenario.scenario_snapshots import scenario_frames, capture_scenario_snapshots
from ..scenario.sessions import deduplicate_scenario_echo
from ..policy.work_settings import video_analysis_model
from ..integrations.openai_accounts import openai_accounts
from .models import validate_video_input, video_prompt_target
from .validation import confirmed_background_conflicts, validate_video_request
from ..previs.previs_timeline import (
    describe_previs,
    timeline_prompt,
    preserve_timeline,
    bind_source_identity,
    compact_timeline,
    native_timeline,
)
from ..assets.character_direction import character_records
from ..audio.character_voice import (
    prepare_character_direction,
    direction_prompt,
    preserve_character_direction,
)
from ..policy.prompt_filter import apply_presentation_rules, attach_presentation_rules
from .results import LostLease
from .guides import verified_guide_inputs, _prepare_spatial_guides, prepare_storyboard_opening
from .submission import SubmissionInputs, submit_prepared
from .seedance_assembly import uses_seedance_user_template
from .event_delivery import build_event_delivery, is_event_job, validate_event_cast
from ..previs.previs_reference import (
    build_execution_contract, verify_execution_source, execution_contract_prompt, execution_asset_bindings,
)

def wan_opening_fallback_job(job, capabilities, assets, *, confirmed):
    options = job['options']
    roles = {asset.get('role') for asset in assets}
    if (not confirmed or getattr(capabilities, 'direction_provider', capabilities.provider) != 'wan' or not is_event_job(options, 'wan')
            or options.get('duration', 0) > REFERENCE_CLIP_SECONDS or options.get('identityComparison')
            or options.get('voiceClips') or options.get('audioAssets')
            or options.get('referenceMode') != 'video' or not {'character', 'object'} <= roles
            or 'spatial' not in capabilities.reference_modes or 'first_frame' not in capabilities.spatial_inputs):
        return None
    return {**job, 'options': {**options, 'referenceMode': 'spatial', 'spatialInput': 'first_frame'}}


def selected_delivery_preflight(contract, options, source_scene, presentation, client):
    capabilities = client.capabilities
    if is_event_job(options, capabilities.provider):
        return build_event_delivery(options, contract, provider=capabilities.direction_provider,
            mode=options.get('referenceMode', 'video'), spatial_input=options.get('spatialInput', 'references'),
            assets=options.get('assets', ()), presentation=presentation,
            text_requirements=scene_text_requirements(source_scene))
    args = dict(output_duration=options['duration'], user_prompt=options['prompt'],
        scene_prompt=options.get('scenePrompt', ''), reference_mode=options.get('referenceMode', 'video'),
        spatial_input=options.get('spatialInput', 'references'), presentation=presentation,
        supports_reference_edit=supports_video_edit(client, options),
        camera_staging=bool(options.get('cameraMp4Reference')),
        max_length=video_prompt_target(capabilities.assembly_prompt_limit, capabilities.prompt_target),
        compact_profile=capabilities.prompt_profile, audio_rule=video_audio_rule(capabilities.direction_provider, options),
        replicate_prompt_limit=capabilities.assembly_prompt_limit if capabilities.prompt_profile == 'seedance-v2' else None)
    if capabilities.direction_provider == 'wan':
        args.update(scoped_wan_mp4=True, asset_files=options.get('assets') or ())
    if capabilities.prompt_profile != 'seedance-v2':
        return build_delivery_prompt(contract, **args)

    from ..audio.character_voice import VoiceContractError
    # Budget-only identities. Real asset/voice binding is still checked before submission.
    cast = [{'character_id': actor['id'], 'label': actor.get('label', actor['id']),
             'aliases': [''.join(alias.split()) for alias in actor.get('label', '').split(',') if alias.strip()],
             'source_object_ids': [actor['id']], 'voice_language': 'ko',
             'voice_description': 'Use the assigned voice.'}
            for actor in contract['execution']['subjects'] if actor.get('kind') == 'human']
    vocal = vocal_overlap_contract(cast, options['prompt'], {}, options['duration'],
        execution_contract=contract, source_prompt=source_scene.get('request') or source_scene.get('scenePrompt'),
        preserve_source_overlap=True,
        text_requirements=scene_text_requirements(source_scene))
    args.update(
        requirements=(source_scene.get('intentQuality') or {}).get('requirements', []))
    if vocal.get('cues') or vocal.get('performances'):
        bindings = [{'characterId': actor['character_id'], 'objectIds': actor['source_object_ids']}
                    for actor in cast]
        try:
            return build_delivery_prompt(contract, **args, cast=cast, asset_bindings=bindings, vocal_cues=vocal)
        except VoiceContractError:
            # Guide/cast evidence is not available yet. Keep the original source
            # context in the estimate and leave strict voice verification to final admission.
            pass
    return build_delivery_prompt(contract, **args)


async def _prepare_submission(self, job, owner, reference, folder, update):
    job_id = job["id"]
    options = dict(job["options"])
    client = self.adapter_for(options)
    capabilities = client.capabilities
    mode = options.get("referenceMode", "video")
    comparison = options.get("identityComparison")
    user_template = uses_seedance_user_template(capabilities, mode, comparison=comparison)
    if not user_template:
        # Queued jobs may predate removal of the duplicated scenario at intake.
        for key in ("prompt", "scenePrompt"):
            if key in options:
                options[key] = deduplicate_scenario_echo(options[key])
    job = {**job, "options": options}
    scene_flow = options.get("sceneFlowPolicy")
    analysis_available = bool(self.service.config.get("OPENAI_API_KEY")) or openai_accounts.has_account
    review_model = video_analysis_model(self.service, options)
    presentation = job.get("metadata", {}).get("promptFilter", {}).get("generationRules", "")

    async def optimize_request(path, body):
        return await self._analysis_request(path, apply_presentation_rules(path, body, presentation))
    if job["state"] not in ("queued", "preparing"):
        raise VideoError(
            "중단된 영상 생성 요청의 접수 여부를 확인할 수 없습니다. 자동 재요청하지 않았습니다. 공급사 작업 내역을 확인하세요."
        )
    metadata = dict(job.get("metadata", {}))
    event_mode = not comparison and is_event_job(options, capabilities.provider)
    if user_template and not event_mode:
        prompt = options["prompt"]
        length, limit = len(prompt), capabilities.assembly_prompt_limit
        metadata.update(
            inputPolicy="seedance-user-template-v1",
            promptBudget={"limit": limit, "beforeCompression": length, "final": length},
            deliveryPreflight={"limit": limit, "characters": length,
                               "sections": {"user_template": length}, "mediaStatus": "not_submitted"},
        )
        if not prompt.strip() or length > limit:
            update(metadata=metadata)
            raise PromptLengthError(f"Seedance 사용자 템플릿 {length}자 · 허용 범위 1~{limit}자")
    spatial = mode in ("spatial", "spatial_motion")
    spatial_input = options.get("spatialInput", "references")
    sends_video = mode in ("video", "spatial_motion")
    update(
        state="preparing",
        message=(
            "공간 가이드와 선택적 동작 참조를 준비합니다."
            if spatial
            else "참고 입력을 준비합니다. "
            + (
                "프리비즈 MP4를 전달합니다."
                if sends_video
                else "프리비즈 MP4는 전달하지 않습니다."
            )
        ),
    )
    source = self.source(job["source"])
    if "path" in source:
        if source["path"].stat().st_size > MAX_REFERENCE_BYTES:
            raise VideoError("참고 MP4는 100MB 이하여야 합니다.")
        await asyncio.to_thread(shutil.copyfile, source["path"], reference)
    else:
        await self.download_source(source, job["source"], reference)
    try:
        metadata.update(await asyncio.to_thread(
            inspect_video, reference, max_duration=None, min_fps=0, check_dimensions=False
        ))
    except VideoError as error:
        metadata["inspectionWarning"] = str(error)
    metadata["sourceIdentity"] = await asyncio.to_thread(
        bind_source_identity, job["source"], reference, metadata.get("sourceIdentity"),
    )
    scene_reference = source_scene_reference(self.service, job['source']) or {}
    excluded = options.get('previsMp4Excluded')
    if excluded:
        metadata['previsReferenceDecision'] = {'mode': 'images', 'reason': excluded}
        logging.getLogger('uvicorn.error').info('[video-reference] job=%s MP4 제외 · %s', job_id, excluded)
    confirmed = None
    if not user_template or event_mode:
        confirmed = None if excluded else metadata.get('executionContract')
        try:
            if confirmed:
                verify_execution_source(confirmed, scene_reference, metadata['sourceIdentity'])
            elif not excluded:
                confirmed = build_execution_contract(scene_reference, metadata['sourceIdentity'])
        except ValueError as error:
            raise VideoError(str(error)) from None
        metadata['executionContract'] = confirmed
        metadata['executionPolicyVersion'] = 'confirmed-execution-v1' if confirmed else None
    if confirmed and not event_mode:
        # A later-intent restaging exemption cannot change an approved executed structure.
        scene_flow = None
        seedance_estimate = capabilities.prompt_profile == 'seedance-v2'
        early_delivery=selected_delivery_preflight(confirmed, options, scene_reference, presentation, client)
        early_sections=[s['text'] for s in early_delivery['sections'] if s['protected']]
        early_prompt = '\n\n'.join(dict.fromkeys(early_sections))
        over_budget = len(early_prompt) > capabilities.assembly_prompt_limit
        metadata['deliveryPreflight']={'diagnostics':early_delivery['diagnostics'],
            'requiredCharacters':len(early_prompt),'limit':capabilities.assembly_prompt_limit,'mediaStatus':'not_submitted',
            'characters':len(early_delivery['prompt']),
            'sections':{s['name']:len(s['text']) for s in early_delivery['sections']},
            'castAndVoice': 'estimated' if seedance_estimate else 'not_bound'}
        if over_budget and seedance_estimate:
            # Estimated cast and media references are not the final Seedance payload.
            metadata['deliveryPreflight']['lengthDecision'] = 'deferred_to_final_delivery'
            logging.getLogger('uvicorn.error').info(
                '[작업 %s] Seedance 사전 추정 %d/%d자 · 최종 재조립 후 길이 검증',
                job_id, len(early_prompt), capabilities.assembly_prompt_limit,
            )
        elif over_budget:
            def save_early_budget(record):
                metadata['promptConsolidation'] = record
                update(metadata=metadata)
            # Include mandatory policy before guide/voice calls; never spend AI
            # requests on an input already impossible to submit.
            await fit_video_prompt(early_prompt, request=None, model=review_model,
                max_length=capabilities.assembly_prompt_limit, context={'generationRules':presentation},
                save=save_early_budget, protected_sections=tuple(early_sections),minimal_context=True)
    metadata['directionCompliance'] = {'status': 'unverified', 'reason': 'final_video_not_reviewed'}
    if sends_video:
        metadata.pop("scenarioSnapshotWarning", None)
    else:
        try:
            scenes = scenario_frames(scene_reference)
            if scenes and not metadata.get("scenarioSnapshots"):
                directory = self.service.archive.safe_path((folder / (owner + "-scenes")).relative_to(self.root))
                captures = await asyncio.to_thread(capture_scenario_snapshots, reference, directory, scenes)
                snapshots = []
                for scene, path in captures:
                    key = f"scenario-snapshot-{job_id}-{owner}-{scene['index']}"
                    self.service.archive.track(key, path, created=job["created"])
                    snapshots.append({**scene, "url": f"/api/video/jobs/{job_id}/scenario-snapshots/{scene['index']}",
                                      "archiveKey": key})
                metadata["scenarioSnapshots"] = snapshots
                metadata.pop("scenarioSnapshotWarning", None)
        except (ArchiveError, GuideError, OSError, ValueError, KeyError, TypeError) as error:
            logging.getLogger(__name__).warning("Scenario snapshots unavailable for job %s (%s)", job_id, type(error).__name__)
            metadata["scenarioSnapshotWarning"] = "프리비즈에서 씬별 스냅샷을 준비하지 못했습니다."
    update(metadata=metadata)
    if user_template and not event_mode:
        metadata["submittedPrompt"] = prompt
        asset_files = []
        for asset in options.get("assets", []):
            current, path = self.assets.get(asset["id"])
            asset_files.append({**current, "path": path})
        return await submit_prepared(self, job, owner, reference, update, SubmissionInputs(
            prepared={"prompt": prompt}, model_reference=reference, sends_video=True,
            comparison=None, mode=mode, spatial=False, spatial_input=spatial_input, separated=False,
            asset_files=asset_files, bundle=None, guide_directory=folder / "guides",
            capabilities=capabilities, generation_prompt=prompt, scene_prompt="", metadata=metadata,
        ))
    model_reference = reference
    original_reference = uses_original_reference_mp4(job['source'], scene_reference, options, mode)
    separated = not user_template and not original_reference and uses_camera_staging(
        options, sends_video=sends_video, confirmed=bool(confirmed), provider=capabilities.direction_provider,
    )
    metadata["inputPolicy"] = "camera-staging-separated-v1" if separated else "original-files-v1"

    update(metadata=metadata, message="영상 프롬프트를 통합·최적화합니다.")
    scene_prompt = options.get("scenePrompt", "")
    generation_prompt = options["prompt"]
    bundle = None
    guide_context = None
    guide_directory = folder / "guides"
    requested_spatial_input = spatial_input
    scene_asset_bindings = (confirmed or {}).get('assetBindings', scene_reference.get('previsAssetBindings', []))
    asset_files = []
    excluded = set((options.get('movieProductionContext') or {}).get('excludedAssetIds', ()))
    selected_assets = {asset['id']: asset for asset in options.get('assets', []) if asset['id'] not in excluded}
    for asset_id, selected in selected_assets.items():
        current, path = self.assets.get(asset_id)
        asset_files.append({**current, **({'backgroundCoverage': selected['backgroundCoverage']}
                                         if 'backgroundCoverage' in selected else {}), 'path': path})

    if confirmed:
        from ..assets.asset_object_bindings import casting_role_order, resolve_scene_asset_bindings
        from ..movie_production import project_asset_bindings
        subjects = confirmed['execution']['subjects']
        scene_asset_bindings = project_asset_bindings(options.get('movieProductionContext'), subjects, scene_asset_bindings)
        scene_asset_bindings, binding_issues = resolve_scene_asset_bindings(
            asset_files, subjects, saved=scene_asset_bindings, request=generation_prompt,
            auto_assign_cast=True, role_order=casting_role_order(subjects, confirmed.get('samples', [])),
        )
        if binding_issues:
            metadata['sceneAssetBindingIssues'] = binding_issues
    bindings_by_asset = {}
    for binding in scene_asset_bindings:
        if binding.get('objectId'):
            bindings_by_asset.setdefault(binding['assetId'], []).append(binding)
    for current in asset_files:
        explicit = current.get('sourceObjectId')
        links = bindings_by_asset.get(current['id'], ())
        bound = list(dict.fromkeys(link['objectId'] for link in links))
        if links and all(link['purpose'] == 'wear' for link in links):
            current['purpose'] = 'wear'
        if confirmed and current['role'] == 'character':
            current.pop('sourceObjectId', None)
            current.pop('sourceObjectIds', None)
            explicit = explicit if explicit in bound else None
        object_ids = [explicit] if explicit else bound
        if explicit:
            current['explicitCastingObjectId'] = explicit
        if len(object_ids) == 1:
            current['sourceObjectId'] = object_ids[0]
        elif len(object_ids) > 1:
            current['sourceObjectIds'] = object_ids
        if object_ids and 'assetBindings' in (confirmed or {}):
            current['confirmedSceneBinding'] = True
    from ..assets.character_profiles import apply_cast_profile, for_asset, pin_character_profiles, reference_profile
    pinned_profiles = pin_character_profiles(metadata, asset_files)
    if 'characterProfiles' not in metadata:
        metadata['characterProfiles'] = pinned_profiles
        update(metadata=metadata)
    original_assets = {asset['id']: asset for asset in asset_files}
    for asset in asset_files:
        profile = for_asset(asset, pinned_profiles)
        if profile:
            asset['characterProfile'] = profile
    if options.get('autoWardrobe') and 'automaticWardrobe' not in metadata:
        from ..assets.automatic_wardrobe import plan_automatic_wardrobe, wardrobe_candidates

        report = {'status': 'execution_unavailable'}
        if confirmed and not comparison and analysis_available:
            original_wardrobe_source = scene_prompt or scene_reference.get('request') or ''
            candidates = wardrobe_candidates(
                confirmed['execution'], asset_files, scene_asset_bindings, generation_prompt,
                original_wardrobe_source, samples=confirmed.get('samples', ()))
            if candidates:
                metadata['automaticWardrobe'] = {'status': 'requesting', 'model': review_model}
                update(metadata=metadata, message='배경과 장면에 어울리는 의상을 정하고 있습니다.')
            report = await plan_automatic_wardrobe(
                optimize_request, review_model, candidates=candidates, assets=asset_files,
                request=generation_prompt, original=original_wardrobe_source)
            if candidates:
                report['model'] = review_model
        elif confirmed and not comparison:
            report = {'status': 'analysis_unavailable'}
        metadata['automaticWardrobe'] = report
        logging.getLogger('uvicorn.error').info(
            '[auto-wardrobe] 작업 %s · 상태 %s · 자동 의상 %d건',
            job_id, report['status'], len(report.get('defaults', ())))
        update(metadata=metadata)
    elif (metadata.get('automaticWardrobe') or {}).get('status') == 'requesting':
        metadata['automaticWardrobe'] = {**metadata['automaticWardrobe'], 'status': 'interrupted'}
        update(metadata=metadata)
    camera_transcript = None
    if ((not event_mode or spatial) and (options.get("previsTranscript") == "camera_timeline_v1" or confirmed)):
        timeline_directory = reference.parent / "camera-timeline"
        try:
            scene_runtime = (scene_reference.get('serverSceneCorrection') or {}).get('runtime')
            logical_duration = confirmed['duration'] if confirmed else metadata.get('duration') or options['duration']
            stored = native_timeline(scene_reference.get('sceneDesign'), logical_duration, runtime=scene_runtime)
            transcript = ({'plan':stored, 'sourceDuration':logical_duration,
                           'method':'rendered_scene_composition' if stored and any('rendered_camera' in s.get('movement','') for s in stored['segments']) else 'stored_scene_design'} if stored else await describe_previs(
                reference, timeline_directory, request=optimize_request, model=review_model,
                brief=scene_prompt + "\n" + generation_prompt, assets=asset_files,
                native=await self.native_scene_manifest(job["source"]),
                cached=metadata.get("previsTranscript"),
                progress=lambda message: update(message=message),
            ))
        finally:
            for path in timeline_directory.glob("layout-*.png"):
                safe = self.service.archive.safe_path(path.relative_to(self.root))
                self.service.archive.track(f"timeline-{job_id}-{path.name}", safe,
                                           created=job["created"], reuse_path=True)
        if transcript.get("sourceSha256") and transcript["sourceSha256"] != metadata["sourceIdentity"]["sha256"]:
            raise VideoError("카메라 분석 원본과 선택한 프리비즈 MP4가 다릅니다.")
        metadata["previsTranscript"] = transcript
        metadata["inputPolicy"] = 'confirmed-execution-v1' if confirmed else scene_flow or "camera-text-endpoints-v1"
        if not confirmed or comparison:
            camera_transcript = timeline_prompt(transcript["plan"], transcript["sourceDuration"],
                                                options["duration"], scene_flow_policy=scene_flow)
        update(metadata=metadata, message=("촬영 타임라인 분석 완료 · 씬 참조 이미지를 구성합니다."
                                          if scene_flow else "촬영 타임라인 분석 완료 · 시작 이미지 1장을 구성합니다."))
    if comparison == "A":
        update(message="캐릭터 참조 이미지를 멤버별로 준비합니다.")
        guide_directory.mkdir(parents=True, exist_ok=True)
        parts = metadata.get("characterAssetParts")
        if parts is None or metadata.get('characterAssetLayout')!='single':
            analyzer = SpatialGuideBuilder(
                optimize_request,
                None,
                model=review_model,
            )
            parts = await analyzer.detect_asset_parts(asset_files)
        if len(parts) > capabilities.reference_image_limit:
            raise GuideError(
                f"참조 이미지는 선택 모델 기준 최대 {capabilities.reference_image_limit}장입니다."
            )
        asset_files = await asyncio.to_thread(
            prepare_asset_parts,
            asset_files,
            parts,
            guide_directory,
            image_constraints=capabilities.image_constraints,
        )
        for asset in asset_files:
            if "bbox" in asset:
                path = self.service.archive.safe_path(asset["path"].relative_to(self.root))
                key = f"guide-{job_id}-{guide_directory.name}-{path.name}"
                self.service.archive.track(key, path, created=job["created"], reuse_path=True)
                asset["mediaType"] = "image/png"
        metadata["characterAssetParts"] = parts
        metadata['characterAssetLayout']='single'
        update(metadata=metadata)
    if spatial:
        if options.get("storyboardFrame"):
            bundle = await asyncio.to_thread(prepare_storyboard_opening, self, job, guide_directory)
            metadata["spatialGuides"] = bundle
            update(metadata=metadata, message="선택한 콘티의 시작 프레임을 적용합니다.")
        else:
            bundle, mode, spatial_input = await self._prepare_spatial_guides(
                job=job,
                owner=owner,
                reference=reference,
                asset_files=asset_files,
                guide_directory=guide_directory,
                scene_prompt=scene_prompt,
                generation_prompt=generation_prompt,
                metadata=metadata,
                update=update,
            )
        spatial = mode in ('spatial', 'spatial_motion')
        sends_video = mode in ('video', 'spatial_motion')
        guide_context = spatial_prompt_context(bundle, spatial_input)
        if metadata.get('previsConflictFallback'):
            guide_context.pop('cameraSummary', None)
        if scene_flow == FIRST_SCENE_CONTINUITY:
            guide_context.update(sceneFlowPolicy=scene_flow, sceneFlowRules=SCENE_FLOW_RULES)
        if spatial_input != "references":
            generation_prompt = scene_text_without_asset_indices(generation_prompt, bundle)
            scene_prompt = scene_text_without_asset_indices(scene_prompt, bundle)
    validate_video_input(
        client,
        mode,
        spatial_input,
        options["duration"],
        options["resolution"],
        options["region"],
        len(asset_files) if spatial_input == "references" or not spatial else 0,
        sequence=True,
    )
    parts = metadata.get("characterAssetParts")
    if not user_template and bundle is None and (parts is None or metadata.get('characterAssetLayout')!='single') and any(asset["role"] == "character" for asset in asset_files):
        parts = await SpatialGuideBuilder(optimize_request, None, model=review_model).detect_asset_parts(asset_files)
        metadata["characterAssetParts"] = parts
        metadata['characterAssetLayout']='single'
        update(metadata=metadata)
    records = character_records(asset_files, None if options.get("storyboardFrame") else bundle, parts=parts)
    if confirmed:
        from ..assets.asset_object_bindings import casting_role_order, resolve_character_links
        for record in records:
            record.update(appearance_authority='registered_asset', casting_kind='human')
        records, metadata['characterLinkStatus'] = resolve_character_links(
            records, confirmed['execution']['subjects'], metadata.get('executionObjectLinks'),
            request=options.get('prompt') or scene_prompt, auto_assign='assetBindings' not in confirmed,
            exact_only='assetBindings' in confirmed,
            role_order=casting_role_order(confirmed['execution']['subjects'], confirmed.get('samples', [])))
    if event_mode:
        validate_event_cast(options, confirmed, records, asset_files, job_id=job_id,
                            text_requirements=scene_text_requirements(scene_reference))
    cast = self.store.register_characters(records) if records else []
    if pinned_profiles:
        profile_request = '\n'.join(dict.fromkeys((scene_prompt, options.get('prompt', ''))))
        ages = {row['subject']: attr['value']
                for row in ((confirmed or {}).get('execution') or {}).get('appearanceDefaults', [])
                for attr in row.get('attributes', []) if attr.get('name') == 'age'}
        cast = [
            apply_cast_profile(actor, profile, profile_request, cast=cast,
                authored_age=ages.get(actor['source_object_ids'][0]) if len(actor.get('source_object_ids', [])) == 1 else None)
            if (profile := reference_profile(original_assets, actor['asset_refs'], pinned_profiles)) else actor
            for actor in cast
        ]

    def direction_owner_check():
        if not self.store.heartbeat(job_id, owner=owner):
            raise LostLease()

    def save_direction(record):
        metadata["characterDirection"] = record
        update(metadata=metadata)

    spatial_suffix = ""
    shared_overhead = binding_cost = 0
    if not event_mode and (not confirmed or comparison):
        prompt_assets = ([{"role": asset["role"]} for asset in options.get("assets", [])]
                         if not spatial or spatial_input == "references" else [])
        prompt_mode = "images" if spatial else mode
        if spatial and (sends_video or comparison != "B" or not bundle["guides"]):
            spatial_suffix = bind_spatial_prompt("", bundle, len(asset_files), spatial_input, sends_video,
                                                *([scene_flow] if scene_flow else []))
        extra_rules_length = len(CAMERA_GUIDE_RULES) + 2 if separated else 0
        shared_overhead = reference_prompt_overhead(
            prompt_assets, duration=options["duration"], reference_mode=prompt_mode,
            policy_text=generation_prompt + "\n" + scene_prompt,
        )
        binding_cost = len(spatial_suffix) + extra_rules_length + (2 if cast else 0) + (2 if camera_transcript else 0)
    if camera_transcript and not confirmed:
        camera_budget = capabilities.assembly_prompt_limit

        def save_camera_budget(record):
            metadata["promptTimeline"] = record
            update(metadata=metadata)

        compacted = await compact_timeline(
            metadata["previsTranscript"]["plan"], metadata["previsTranscript"]["sourceDuration"],
            options["duration"], request=optimize_request if analysis_available else None, model=review_model,
            max_chars=camera_budget, cached=metadata.get("promptTimeline"), save=save_camera_budget,
            check_owner=direction_owner_check, progress=lambda message: update(message=message),
            scene_flow_policy=scene_flow,
        )
        camera_transcript = compacted["text"]
        metadata["promptTimeline"] = compacted
    character_budget = capabilities.assembly_prompt_limit
    character_context = {**(guide_context or {}), "previsTimeline":
                         metadata.get("previsTranscript", {}).get("plan")}
    if event_mode:
        direction = {'status': 'confirmed_event_direction', 'cast': cast, 'plan': {}}
    else:
        direction = await prepare_character_direction(
            optimize_request if analysis_available else None, store=self.store, cast=cast, model=review_model,
            user_prompt=options["prompt"], scene_prompt=scene_prompt, duration=options["duration"],
            source_identity=metadata["sourceIdentity"], context=character_context,
            cached=metadata.get("characterDirection"), save=save_direction,
            progress=lambda message: update(message=message), check_owner=direction_owner_check,
            max_chars=character_budget, execution_contract=confirmed,
        )
    metadata["characterDirection"] = direction
    if confirmed:
        # Binding facts may be filled after guide mapping; the execution/source pin stays unchanged.
        try:
            bindings = execution_asset_bindings(confirmed['execution']['subjects'], direction['cast'],
                                                metadata.get('executionObjectLinks'))
            if any(old.get('objectIds') and not any(new['characterId']==old['characterId']
                    and new['objectIds']==old['objectIds']
                    and set(new['assetIds'])==set(old['assetIds']) for new in bindings)
                    for old in confirmed.get('bindings',[])):
                raise ValueError('확정된 캐릭터·에셋 연결이 변경됐습니다.')
        except ValueError as error:
            raise VideoError(str(error)) from None
    metadata.pop("excludedCameraReferenceObjects", None)
    metadata.pop("cameraReferenceFallback", None)
    if separated and sends_video:
        excluded_object_ids = []
        if confirmed and capabilities.direction_provider == "wan":
            reference_assets = asset_files if not spatial or spatial_input == "references" else []
            mapping = bundle or {}
            mapped_object_ids = {
                entity["sourceObjectIds"][0]
                for entity in mapping.get("mapping", {}).get("entities", [])
                if len(entity.get("sourceObjectIds", [])) == 1
                and any(len(matches) == 1 for matches in mapped_asset_image_matches(
                    entity, mapping.get("assetParts", []), reference_assets,
                ))
            }
            excluded_object_ids = unbound_camera_reference_ids(
                confirmed["execution"]["subjects"], reference_assets, bindings,
                metadata.get("executionObjectLinks"), mapped_object_ids=mapped_object_ids,
            )
        metadata["excludedCameraReferenceObjects"] = excluded_object_ids
        project_id = scene_project_id(self.service, job["source"], options.get("sceneProjectId"))
        actor_reference = options.get("cameraActorReference")
        contact_objects = []
        if actor_reference == "oriented_proxy" and confirmed:
            prop_ids = {row["id"] for row in confirmed["execution"]["subjects"] if row["kind"] == "prop"}
            contact_objects = sorted({row["target"] for row in (confirmed.get("contactValidation") or {}).get("checks", ())
                                      if row.get("status") == "observed" and row.get("target") in prop_ids})
        def save_camera_reference(record):
            metadata["cameraReference"] = record
            update(metadata=metadata)
        camera_reference = await prepare_camera_reference(
            self.service.client, project_id, reference.parent / (owner + "-camera-staging.mp4"),
            metadata.get("cameraReference"), save_camera_reference,
            lambda message: update(message=message),
            authentication=getattr(self.service, 'auth', None),
            excluded_object_ids=excluded_object_ids,
            hide_actor_markers=capabilities.direction_provider == "wan",
            **({"actor_reference": actor_reference, "contact_objects": contact_objects} if actor_reference else {}),
        )
        if camera_reference is None:
            if actor_reference:
                raise VideoError("선택한 인물 표식의 카메라·배치 MP4를 준비하지 못했습니다.")
            requested_mode = mode
            mode = "images" if asset_files else "text"
            spatial = sends_video = separated = False
            bundle = None
            spatial_input = "references"
            metadata.pop("cameraMp4Input", None)
            metadata.pop("characterReferenceDelivery", None)
            metadata["cameraReferenceFallback"] = {
                "reason": "no_visible_scene_landmarks", "requestedMode": requested_mode,
                "effectiveMode": mode,
            }
            opening_job = wan_opening_fallback_job(job, capabilities, asset_files, confirmed=confirmed)
            if opening_job is not None:
                validate_video_input(client, 'spatial', 'first_frame', options['duration'],
                                     options['resolution'], options['region'], 0)
                metadata['executionAssetBindings'] = bindings
                generation_prompt = (generation_prompt
                    + '\n\nRender the actual opening shot with the assigned people wearing their resolved garments. '
                      'Never show a separate garment reference, portrait panel or an intermediate reveal.')
                metadata['cameraReferenceFallback'].update(effectiveMode='spatial', spatialInput='first_frame')
                update(metadata=metadata, message='카메라 MP4 대신 첫 장면의 인물과 의상을 담은 시작 이미지를 준비합니다.')
                bundle, mode, spatial_input = await self._prepare_spatial_guides(
                    job=opening_job, owner=owner, reference=reference, asset_files=asset_files,
                    guide_directory=guide_directory, scene_prompt=scene_prompt,
                    generation_prompt=generation_prompt, metadata=metadata, update=update)
                if (mode, spatial_input) != ('spatial', 'first_frame'):
                    raise GuideError('카메라 MP4를 대체할 첫 장면 이미지가 확정되지 않았습니다.')
                job = opening_job
                spatial = True
                model_reference = reference
            else:
                logging.getLogger("uvicorn.error").info(
                    "[video-reference] 작업 %s · 화면 기준점 없음\n  입력 방식 %s", job_id, mode)
                update(metadata=metadata, message="카메라·배치 정보를 텍스트로 전달합니다.")
        else:
            model_reference = camera_reference
            try:
                self.service.archive.track("camera-guide-" + job_id + "-" + owner,
                                           model_reference, created=job["created"])
            except BaseException:
                model_reference.unlink(missing_ok=True)
                raise
    reference_duration = max(options["duration"], metadata.get("duration") or 0)
    split_sequence = capabilities.max_sequence_duration and options["duration"] > capabilities.max_duration
    if separated and sends_video and not split_sequence and (options.get("cameraMp4Reference") or (
        capabilities.direction_provider == "wan" and reference_duration <= REFERENCE_CLIP_SECONDS
    )):
        metadata["cameraMp4Input"] = await asyncio.to_thread(inspect_camera_mp4, model_reference, capabilities.provider)
    if (confirmed or event_mode) and not comparison:
        if confirmed:
            metadata['executionAssetBindings'] = bindings
        return await _prepare_selected_submission(self,job,owner,reference,folder,update,
            metadata=metadata,contract=confirmed,direction=direction,asset_files=asset_files,
            bundle=bundle,guide_directory=guide_directory,mode=mode,spatial=spatial,
            spatial_input=spatial_input,model_reference=model_reference,scene_prompt=scene_prompt,
            generation_prompt=generation_prompt,character_context=character_context,
            presentation=presentation,client=client,review_model=review_model,
            request=optimize_request if analysis_available else None,check_owner=direction_owner_check,
            source_scene=scene_reference)
    if confirmed:
        confirmed = build_execution_contract(scene_reference, metadata['sourceIdentity'], cast=direction['cast'],
                                              object_links=metadata.get('executionObjectLinks'))
        metadata['executionContract'] = confirmed
        camera_transcript = execution_contract_prompt(confirmed, options['duration'])
        metadata['promptTimeline'] = {'status': 'ready', 'method': 'python_confirmed_execution',
                                      'contractSha256': confirmed['sha256'], 'aiCalls': 0,
                                      'encoding':('lossless_schema_records' if 'RECORD ENCODING:' in camera_transcript else
                                                  'lossless_row_tables' if 'TABLE ENCODING:' in camera_transcript else 'json'),
                                      'characters':len(camera_transcript),
                                      'unpackedCharacters':len(execution_contract_prompt(confirmed, options['duration'], compact=False))}
    prompt_direction = {key: direction[key] for key in ("status", "cast", "plan")}
    if capabilities.direction_provider == "wan":
        prompt_direction["cast"] = [
            {key: value for key, value in actor.items() if key != "defaultPersona"}
            for actor in direction["cast"]
        ]
    character_contract = direction_prompt(prompt_direction["cast"], direction["plan"]) if cast else ""
    vocal_cues = vocal_overlap_contract(direction['cast'], options['prompt'],
                                        character_context, options['duration'],
                                        source_duration=metadata.get('previsTranscript', {}).get('sourceDuration'), execution_contract=confirmed,
                                        wan_language=capabilities.direction_provider == 'wan',
                                        text_requirements=scene_text_requirements(scene_reference))
    metadata['vocalOverlap'] = vocal_cues
    if vocal_cues['prompt']:
        character_contract += '\n' + vocal_cues['prompt']
    if text_direction := visual_text_instructions(vocal_cues.get('textDirections', ())):
        character_contract = '\n'.join(filter(None, (character_contract, 'IN-SCENE TEXT\n' + text_direction)))
    scene_budget = capabilities.assembly_prompt_limit
    metadata["promptBudget"] = {
        "limit": capabilities.assembly_prompt_limit, "scope": "combined", "commonRules": shared_overhead,
        "camera": len(camera_transcript or ""), "characters": len(character_contract),
        "bindings": binding_cost, "sceneAndRules": scene_budget,
        "sceneContent": scene_budget - shared_overhead,
    }
    guide_context = {**(guide_context or {}), "characterDirection": prompt_direction}
    update(metadata=metadata)
    if comparison:
        # Keep the scene and motion directions identical between A and B.
        common_prompt = (
            f'Scene and camera brief:\n{options.get("scenePrompt", "")}\n\n'
            f'Latest direction (takes priority):\n{options["prompt"]}\n\n'
            + (PREVIS_RULES + "\n" if sends_video else "")
            + "Preserve the intended cast and wardrobe throughout the shot. "
            "Use natural movement and follow the requested choreography and camera work."
        )
        if comparison == "A":
            reference_roles = []
            for index, asset in enumerate(asset_files, 1):
                label = asset.get("label") or asset.get("name") or asset["role"]
                reference_roles.append(f"Image {index}: {asset['role']} reference for {label}.")
            common_prompt += "\n\n" + "\n".join(reference_roles)
        metadata["identityComparison"] = {
            "requested": comparison,
            "comparable": comparison == "A" or bool(bundle["guides"]),
        }
        prepared = {"prompt": common_prompt, "optimization": "comparison-shared-prompt"}
    else:
        prepared = await optimize_video_prompt(
            generation_prompt,
            prompt_assets,
            scene_prompt=scene_prompt,
            duration=options["duration"],
            reference_mode="images" if spatial else mode,
            request=optimize_request if analysis_available else None,
            model=review_model,
            cached=(
                {**metadata, "submittedPrompt": metadata.get("optimizedBasePrompt", "")}
                if spatial
                else metadata
            ),
            guide_context=guide_context,
            max_length=scene_budget,
        )
    if spatial:
        # Optimizer cache stores the scene prompt; guide roles are bound once below.
        metadata["optimizedBasePrompt"] = prepared["prompt"]
        if sends_video or comparison != "B" or not metadata["identityComparison"]["comparable"]:
            prepared["prompt"] = bind_spatial_prompt(
                prepared["prompt"], bundle, len(asset_files), spatial_input, sends_video,
                *([scene_flow] if scene_flow else [])
            )
    reference_rules = ((camera_transcript,) if camera_transcript else
                       (PREVIS_RULES, CAMERA_GUIDE_RULES) if separated else
                       (PREVIS_RULES,) if sends_video else ())
    if presentation:
        reference_rules = (*reference_rules, presentation)
        prepared["prompt"] = attach_presentation_rules(prepared["prompt"], presentation)
    if scene_flow == FIRST_SCENE_CONTINUITY:
        reference_rules = (*reference_rules, SCENE_FLOW_RULES)
    if character_contract:
        reference_rules = (*reference_rules, character_contract)
        prepared["prompt"] = preserve_character_direction(prepared["prompt"], character_contract, None)
    if camera_transcript:
        prepared["prompt"] = preserve_timeline(prepared["prompt"], camera_transcript, None)
    if separated and CAMERA_GUIDE_RULES not in prepared["prompt"]:
        prepared["prompt"] += "\n\n" + CAMERA_GUIDE_RULES
    review_images = list(asset_files) if not spatial or spatial_input == "references" else []
    if spatial:
        review_images += [
            {
                "path": guide_directory / guide["name"],
                "role": "composition",
                "label": f'composition at {guide["time"]:.3f}s',
            }
            for guide in bundle["guides"]
        ]
    prepared["prompt"], input_report = await validate_video_request(
        optimize_request if analysis_available else None,
        model=review_model,
        prompt=prepared["prompt"],
        user_prompt=options["prompt"],
        scene_prompt=options.get("scenePrompt", ""),
        images=review_images,
        reference=model_reference if sends_video else None,
        reference_rules=reference_rules,
        directory=folder / "validation" / owner,
        prompt_limit=capabilities.assembly_prompt_limit,
        defer_length_check=True,
        guide_context=guide_context,
        character_direction=prompt_direction,
        cached=metadata.get("inputValidation"),
        progress=lambda message: update(message=message),
    )
    if camera_transcript:
        prepared["prompt"] = preserve_timeline(prepared["prompt"], camera_transcript, None)
    if character_contract:
        prepared["prompt"] = preserve_character_direction(prepared["prompt"], character_contract, None)
    prepared["prompt"] = attach_presentation_rules(prepared["prompt"], presentation)
    if scene_flow == FIRST_SCENE_CONTINUITY and SCENE_FLOW_RULES not in prepared["prompt"]:
        prepared["prompt"] += "\n\n" + SCENE_FLOW_RULES
    required_texts = [value for item in direction["cast"]
                      for value in (item["character_id"], item["voice_profile_id"])]
    required_texts += [entry["text"] for entry in (direction["plan"] or {}).get("dialogues", [])]
    if vocal_cues['prompt']:
        required_texts.append(vocal_cues['prompt'])
    if scene_flow == FIRST_SCENE_CONTINUITY:
        required_texts.append(SCENE_FLOW_RULES)
    if presentation:
        required_texts.append(presentation)
    if camera_transcript:
        if confirmed:
            required_texts.append(camera_transcript)
        required_texts += re.findall(r"\d+\.\d{3}–\d+\.\d{3}s", camera_transcript)
        required_texts += re.findall(r"Critical action \d+\.\d{3}s", camera_transcript)
    prepared["prompt"] = KOREAN_ATMOSPHERE_RULE + "\n\n" + prepared["prompt"]
    audio_rule = video_audio_rule(capabilities.direction_provider, options)
    if audio_rule:
        prepared["prompt"] = audio_rule + "\n\n" + prepared["prompt"]
        required_texts.append(audio_rule)
    edit_rule = ''
    if sends_video:
        if options.get('cameraMp4Reference'):
            edit_rule = CAMERA_MP4_RULE
        elif confirmed and supports_video_edit(client, options):
            edit_rule = PREVIS_VIDEO_EDIT_RULES
    if edit_rule:
        if edit_rule not in prepared['prompt']:
            prepared['prompt'] = edit_rule + '\n\n' + prepared['prompt']
        required_texts.append(edit_rule)

    def save_final_prompt(record):
        metadata["promptConsolidation"] = record
        update(metadata=metadata)

    metadata["promptBudget"]["beforeConsolidation"] = len(prepared["prompt"])
    fitted = await fit_video_prompt(
        prepared["prompt"], request=optimize_request if analysis_available else None, model=review_model,
        max_length=capabilities.assembly_prompt_limit, required_texts=required_texts,
        context={"characterDirection": prompt_direction,
                 "generationRules": presentation},
        cached=metadata.get("promptConsolidation"), save=save_final_prompt,
        check_owner=direction_owner_check, progress=lambda message: update(message=message),
        protected_sections=tuple(x for x in (camera_transcript,edit_rule) if x) if confirmed else (),
    )
    prepared["prompt"] = fitted["prompt"]
    metadata["promptConsolidation"] = fitted
    input_report["resolvedPrompt"] = prepared["prompt"]
    metadata["promptBudget"]["final"] = len(prepared["prompt"])
    logging.getLogger("uvicorn.error").debug(
        "[video-prompt-budget] job=%s lengths=%s", job_id,
        json.dumps(metadata["promptBudget"], ensure_ascii=False),
    )
    logging.getLogger("uvicorn.error").info(
        "[작업 %s] 프롬프트 준비 · %d/%d자 · 여유 %d자", job_id,
        len(prepared["prompt"]), capabilities.assembly_prompt_limit,
        capabilities.assembly_prompt_limit - len(prepared["prompt"]),
    )
    metadata["inputValidation"] = input_report
    logging.getLogger("uvicorn.error").debug(
        "[video-validation] job=%s input=%s reviews=%s issues=%s",
        job_id,
        input_report["status"],
        len(input_report["attempts"]),
        json.dumps(input_report["issues"], ensure_ascii=False),
    )
    validation_logger = logging.getLogger("uvicorn.error")
    validation_log = validation_logger.info if input_report["status"] == "passed" else validation_logger.warning
    validation_log(
        "[작업 %s] 영상 입력 검증 · %s · 검토 %d회 · 확인 사항 %d건", job_id,
        "통과" if input_report["status"] == "passed" else input_report["status"],
        len(input_report["attempts"]), len(input_report["issues"]),
    )
    voice_diagnostics = None
    try:
        voice_diagnostics = build_voice_diagnostics(job_id, {**options, "scenePrompt": scene_prompt}, direction, prepared["prompt"])
        metadata["voiceDiagnostics"] = voice_diagnostics
    except Exception:
        pass
    metadata.update(
        submittedPrompt=prepared["prompt"],
        promptOptimization=prepared["optimization"],
        promptPolicyVersion=PROMPT_POLICY_VERSION,
    )
    update(metadata=metadata, message="참고 자료를 업로드하고 영상 생성을 준비합니다.")
    return await submit_prepared(self, job, owner, reference, update, SubmissionInputs(
        prepared=prepared,
        model_reference=model_reference,
        sends_video=sends_video,
        comparison=comparison,
        mode=mode,
        spatial=spatial,
        spatial_input=spatial_input,
        separated=separated,
        asset_files=asset_files,
        bundle=bundle,
        guide_directory=guide_directory,
        capabilities=capabilities,
        generation_prompt=generation_prompt,
        scene_prompt=scene_prompt,
        metadata=metadata,
    ))


def _assemble_fixed_delivery(job, update, *, metadata, contract, direction, asset_files,
        bundle, mode, spatial, spatial_input, model_reference, reference, scene_prompt,
        generation_prompt, character_context, presentation, client, source_scene):
    options = job['options']
    sends_video = mode in ('video', 'spatial_motion')
    cast = direction['cast']
    bindings = metadata.get('executionAssetBindings')
    speakers = execution_speaker_cast(contract['execution']['subjects'], cast,
                                      contract.get('bindings', ()) if bindings is None else bindings)
    vocal=vocal_overlap_contract([*cast, *speakers],options['prompt'],character_context,options['duration'],
        source_duration=metadata.get('previsTranscript',{}).get('sourceDuration'),execution_contract=contract,
        source_prompt=source_scene.get('request') or source_scene.get('scenePrompt'),
        dialogue_field_only=client.capabilities.direction_provider == 'wan',
        wan_language=client.capabilities.direction_provider == 'wan',
        preserve_source_overlap=client.capabilities.prompt_profile == 'seedance-v2',
        text_requirements=scene_text_requirements(source_scene))
    active_speakers = {speaker for cue in vocal['cues'] for speaker in cue['speaker_ids']}
    active_speakers.update(row['subject'] for row in vocal['performances'])
    audio_rule=video_audio_rule(client.capabilities.direction_provider, options)
    from ..audio.character_voice import VoiceContractError
    metadata['vocalOverlap']=vocal
    try:
        delivery=build_delivery_prompt(contract,output_duration=options['duration'],
            user_prompt=generation_prompt,scene_prompt=scene_prompt,cast=direction['cast'],voice_plan=direction['plan'],
            asset_files=asset_files,bundle=bundle,reference_mode=mode,spatial_input=spatial_input,
            presentation=presentation,audio_rule=audio_rule,vocal_cues=vocal,
            audio_driven=client.capabilities.direction_provider == 'wan' and
                         (bool(options.get('voiceClips')) or music_drives_lip_sync(options)),
            supports_reference_edit=supports_video_edit(client, options),
            camera_staging=bool(options.get("cameraMp4Reference") or model_reference != reference),
            requirements=(source_scene.get('intentQuality') or {}).get('requirements',[]),
            object_links=metadata.get('executionObjectLinks'),asset_bindings=metadata.get('executionAssetBindings'),
            opening_conflicts=(metadata.get('previsConflictFallback') or {}).get('fields', ()),
            wan_dialogue=client.capabilities.direction_provider == 'wan',
            scoped_wan_mp4=client.capabilities.direction_provider == 'wan',
            excluded_camera_objects=metadata.get('excludedCameraReferenceObjects', ()),
            max_length=video_prompt_target(client.capabilities.prompt_limit, client.capabilities.prompt_target),
            compact_profile=client.capabilities.prompt_profile,
            job_id=job['id'],
            automatic_wardrobe=(metadata.get('automaticWardrobe') or {}).get('defaults'),
            execution_speakers=[actor for actor in speakers if actor['character_id'] in active_speakers],
            replicate_prompt_limit=(client.capabilities.assembly_prompt_limit
                                    if client.capabilities.prompt_profile == 'seedance-v2' else None))
    except VoiceContractError as error:
        metadata['voiceContractValidation']={'status':'blocked','stage':'video_preparation',
            'issues':error.issues,'scenePreserved':True,'additionalAiCalls':0}
        update(metadata=metadata)
        raise
    metadata['voiceContractValidation']=delivery['diagnostics']['vocalContractValidation']
    metadata['deliveryDirection']=delivery
    metadata['vocalOverlap']=vocal
    metadata['executionPolicyVersion']='selected-execution-v1'
    metadata['promptTimeline']={'status':'ready','method':'python_selected_direction',
        'contractSha256':contract['sha256'],'aiCalls':0,'encoding':'selected_events',
        'characters':len(delivery['prompt'])}
    # Expensive legacy serialization is an opt-in DEBUG comparison, never model input.
    legacy = None
    if logging.getLogger('uvicorn.error').isEnabledFor(logging.DEBUG):
        legacy=build_reference_prompt(generation_prompt,
            [{'role':a['role']} for a in asset_files] if not spatial or spatial_input=='references' else [],
            scene_prompt=scene_prompt,duration=options['duration'],reference_mode='images' if spatial else mode)
        if spatial:legacy=bind_spatial_prompt(legacy,bundle,len(asset_files),spatial_input,sends_video)
        if direction['cast']:legacy=preserve_character_direction(legacy,direction_prompt(direction['cast'],direction['plan']),None)
        legacy=preserve_timeline(legacy,execution_contract_prompt(contract,options['duration']),None)
        legacy=attach_presentation_rules(legacy,presentation)
        legacy=KOREAN_ATMOSPHERE_RULE+'\n\n'+legacy
        if audio_rule:legacy=audio_rule+'\n\n'+legacy
        if sends_video and supports_video_edit(client, options):legacy=PREVIS_VIDEO_EDIT_RULES+'\n\n'+legacy
    diagnostics={**delivery['diagnostics'],'comparison':{'sameExecutionContract':contract['sha256'],
        'legacyAssembledCharacters':len(legacy) if legacy is not None else None,'selectedAssembledCharacters':len(delivery['prompt']),
        'kind':'debug_same_input_replay' if legacy is not None else 'legacy_replay_skipped',
        'finalVideoFidelity':'not_assessed','legacyAICalls':None,'legacyTokens':None},
        'requiredDirectionPreservation':delivery['coverage'],
        'supportedGeometryControls':[],'controlAuthority':'generative reference and event text; no hard 3D controller',
        'actualMedia':{'payloadStatus':'not_prepared','referenceVideoSent':False}}
    metadata['deliveryDiagnostics']=diagnostics
    metadata['submittedPrompt']=delivery['prompt']
    timing_warnings = [row for row in diagnostics['audioDirectionStatus']['timing']
                       if row.get('kind') in ('dialogue_scene_time_budget_exceeded',
                                          'dialogue_scene_vocal_window_unresolved')]
    message = '핵심 연출을 선별하고 중복된 전달 정보를 통합했습니다.'
    if timing_warnings:
        scenes = ', '.join(str(row['sourceScene'] + 1) for row in timing_warnings)
        message = f'대사 시간 부족 또는 충돌 · 씬 {scenes} · 원문과 씬 시간 유지'
        logging.getLogger('uvicorn.error').warning('[voice-timing] job=%s %s', job['id'], message)
    update(metadata=metadata,message=message)
    return delivery, diagnostics


async def _prepare_selected_submission(self,job,owner,reference,folder,update,*,metadata,contract,
        direction,asset_files,bundle,guide_directory,mode,spatial,spatial_input,model_reference,
        scene_prompt,generation_prompt,character_context,presentation,client,review_model,request,check_owner,
        source_scene=None):
    """Native execution delivery replaces the legacy chain of repeated appends."""
    options=job['options'];sends_video=mode in ('video','spatial_motion')
    if source_scene is None:
        source_scene=source_scene_reference(self.service,job['source']) or {}
    event_mode = is_event_job(options, getattr(client.capabilities, 'provider', None))
    if event_mode:
        guide_assets = [asset for asset in asset_files if not asset.get('locationWindow')]
        asset_files = guide_assets
        if client.capabilities.direction_provider == 'wan' and sends_video and (
                not spatial or spatial_input == 'references'):
            from .location_background import prepare_location_backgrounds
            guides = (bundle or {}).get('guides', ())
            render = (metadata.get('cameraReference') or {}).get('render') or {}
            # Original previs and opening guides can contain performers or proxies.
            background_reference = (model_reference if model_reference != reference
                                    and render.get('characters') == 0 else None)
            backgrounds = await prepare_location_backgrounds(
                self.service, background_reference, reference.parent / 'location-backgrounds', contract, asset_files,
                output_duration=options['duration'],
                image_capacity=client.capabilities.reference_image_limit - len(asset_files) - len(guides),
                presentation=presentation, check_owner=check_owner,
            )
            replaced = {asset_id for background in backgrounds for asset_id in background['sourceBackgroundAssetIds']}
            asset_files = [asset for asset in asset_files if asset.get('id') not in replaced] + backgrounds
            metadata['locationBackgroundReferences'] = [
                {'id': asset['id'], 'time': asset['locationWindow'],
                 'sourceAssetIds': asset['sourceBackgroundAssetIds']} for asset in backgrounds
            ]
        delivery = build_event_delivery(options, contract, provider=client.capabilities.direction_provider, mode=mode,
            spatial_input=spatial_input, assets=asset_files, guides=(bundle or {}).get('guides', ()),
            cast=direction['cast'], presentation=presentation, asset_bindings=metadata.get('executionAssetBindings', ()),
            job_id=job['id'],
            wardrobe_bindings=(bundle or {}).get('wardrobeBindings'),
            automatic_wardrobe=(metadata.get('automaticWardrobe') or {}).get('defaults'),
            text_requirements=scene_text_requirements(source_scene),
            continuous_sequence=(client.capabilities.provider == 'wan' or bool(
                client.capabilities.max_sequence_duration and options['duration'] > client.capabilities.max_duration
            )))
        diagnostics = delivery['diagnostics']
        asset_files = [asset_files[index-1] for index in delivery['referenceAssetIndices']]
        if mode == 'images' and not asset_files and not (bundle or {}).get('guides'):
            mode = 'text'
        omissions = diagnostics['omittedReferenceAssets']
        if omissions:
            previous = metadata.get('omittedWardrobeReferences', ())
            metadata['omittedWardrobeReferences'] = [*previous, *(row for row in omissions if row not in previous)]
        if omissions or diagnostics['authoredEntranceCards']:
            logging.getLogger('uvicorn.error').info(
                '[video-event-delivery] 작업 %s · 장면 연출 준비\n  등장 씬 %s · 미확정 의상 제외 %s',
                job['id'], {ident: card+1 for ident, card in diagnostics['authoredEntranceCards'].items()},
                [row['assetId'] for row in omissions])
        metadata.update(deliveryDirection=delivery, submittedPrompt=delivery['prompt'],
            deliveryDiagnostics=diagnostics, executionPolicyVersion='confirmed-event-v1',
            promptTimeline={'method': 'confirmed_event_direction', 'aiCalls': 0})
    else:
        delivery, diagnostics = _assemble_fixed_delivery(job, update, metadata=metadata, contract=contract,
            direction=direction, asset_files=asset_files, bundle=bundle, mode=mode, spatial=spatial,
            spatial_input=spatial_input, model_reference=model_reference, reference=reference,
            scene_prompt=scene_prompt, generation_prompt=generation_prompt, character_context=character_context,
            presentation=presentation, client=client, source_scene=source_scene)
    protected=tuple(s['text'] for s in delivery['sections'] if s['protected'])
    if not spatial or spatial_input=='references':
        from ..assets.character_direction import project_identity_references
        from .adapters.replicate import HAPPYWAN_MODEL
        subjects = ((contract or {}).get('execution') or {}).get('subjects') or [
            {'id': ident, 'kind': 'human'} for actor in direction['cast']
            if actor.get('casting_kind', 'human') == 'human'
            for ident in (actor.get('source_object_ids') or [actor['character_id']])
        ]
        if client.capabilities.direction_provider == 'wan':
            from ..integrations.openai_accounts import ACCOUNT_DB_FIELD
            from .worn_styles import project_worn_styles
            asset_files = await asyncio.to_thread(
                project_worn_styles, self.assets, asset_files, delivery.get('appearanceTimeline'),
                metadata.get('executionAssetBindings'), options['duration'],
                account=options.get(ACCOUNT_DB_FIELD),
            )
            worn_references = [
                {'assetId': asset['id'], 'referenceAssetId': asset['wornStyleReferenceId']}
                for asset in asset_files if asset.get('wornStyleReferenceId')
            ]
            if worn_references:
                metadata['wornStyleReferences'] = worn_references
                logging.getLogger('uvicorn.error').info(
                    '[worn-style] 작업 %s · 저장된 착용 참조 %d장 재사용', job['id'], len(worn_references))
        identity_options = {'subjects': subjects}
        if client.capabilities.model == HAPPYWAN_MODEL:
            identity_options['preserve_sheet_panel'] = True
        asset_files, identity_projection = await asyncio.to_thread(
            project_identity_references, asset_files, delivery.get('appearanceTimeline'),
            metadata.get('executionAssetBindings'), reference.parent/'identity', **identity_options)
        metadata['identityReferenceProjection']=identity_projection
        update(metadata=metadata)
    if event_mode and uses_seedance_user_template(client.capabilities, mode):
        prompt = delivery['prompt']
        length, limit = len(prompt), client.capabilities.assembly_prompt_limit
        metadata.update(inputPolicy='seedance-event-template-v1',
                        promptBudget={'limit': limit, 'beforeCompression': length, 'final': length},
                        deliveryPreflight={'limit': limit, 'characters': length, 'mediaStatus': 'not_submitted',
                                           'sections': diagnostics['sectionCharacters']})
        if not prompt.strip() or length > limit:
            update(metadata=metadata)
            raise PromptLengthError(f"Seedance 씬 연출 {length}자 · 허용 범위 1~{limit}자")
        return await submit_prepared(self, job, owner, reference, update, SubmissionInputs(
            prepared={'prompt': prompt}, model_reference=reference, sends_video=True,
            comparison=None, mode=mode, spatial=False, spatial_input=spatial_input, separated=False,
            asset_files=asset_files, bundle=None, guide_directory=guide_directory,
            capabilities=client.capabilities, generation_prompt=prompt, scene_prompt='', metadata=metadata,
        ))
    review_images=list(asset_files) if not spatial or spatial_input=='references' else []
    if spatial:
        review_images += [{'path':guide_directory/g['name'],'role':'composition','label':'confirmed opening'} for g in bundle['guides']]
    review_lookup = getattr(getattr(self, 'store', None), 'reusable_input_review', None)
    background_request = ((generation_prompt or scene_prompt)
                          if client.capabilities.direction_provider == 'wan' and not spatial
                          and (mode == 'video' or metadata.get('cameraReferenceFallback')) else '')
    prompt,input_report=await validate_video_request(request,model=review_model,prompt=delivery['prompt'],
        user_prompt='',scene_prompt='',images=review_images,reference=model_reference if sends_video else None,
        reference_rules=protected,directory=folder/'validation'/owner,prompt_limit=client.capabilities.assembly_prompt_limit,
        defer_length_check=True,assembled_delivery=True,cached=metadata.get('inputValidation'),
        cache_lookup=(lambda fingerprint,version:review_lookup(job['source'],fingerprint,version)) if review_lookup else None,
        appearance_timeline=delivery.get('appearanceTimeline'), progress=lambda message:update(message=message),
        background_request=background_request)
    conflicts = confirmed_background_conflicts(input_report.get('backgroundConflicts'), review_images, background_request)
    metadata.pop('backgroundReferenceCorrection', None)
    if conflicts:
        metadata['backgroundReferenceCorrection'] = {
            'status': 'asset_priority_retained',
            'retained': [{**row, 'assetId': review_images[row['imageIndex'] - 1].get('id')} for row in conflicts],
        }
        logging.getLogger('uvicorn.error').info(
            '[video-background] job=%s · 요청 장소와 다름 · 배경 에셋 우선 유지 · 이미지 %s',
            job['id'], sorted(row['imageIndex'] for row in conflicts))
    if spatial and contract and bundle and input_report.get('imageCorrections'):
        from .guides import guide_appearance_repairs, opening_conflict_fallback, use_opening_conflict_fallback
        findings = guide_appearance_repairs(input_report, review_images, bundle, delivery.get('appearanceTimeline'),
                                            time_scale=options['duration']/contract['duration'])
        if any(finding['index'] == 0 for finding in findings):
            fallback = opening_conflict_fallback(contract, bundle, asset_files, client.capabilities,
                                                 comparison=None, mode=mode, spatial_input=spatial_input,
                                                 reviewed_appearance=True)
            if fallback:
                metadata['openingConflictReview'] = input_report
                bundle, mode, spatial_input = use_opening_conflict_fallback(metadata, fallback, bundle, job['id'], update)
                return await _prepare_selected_submission(
                    self, job, owner, reference, folder, update, metadata=metadata, contract=contract,
                    direction=direction, asset_files=guide_assets if event_mode else asset_files,
                    bundle=bundle, guide_directory=guide_directory, mode=mode, spatial=False, spatial_input=spatial_input, model_reference=model_reference,
                    scene_prompt=scene_prompt, generation_prompt=generation_prompt, character_context=character_context,
                    presentation=presentation, client=client, review_model=review_model, request=request,
                    check_owner=check_owner, source_scene=source_scene)
    previous_appearance_repair = metadata.get('guideAppearanceRepair')
    if spatial and bundle and not options.get("storyboardFrame") and (input_report.get('imageCorrections') or
            (previous_appearance_repair or {}).get('status') in ('repairing', 'rechecking', 'failed', 'unresolved', 'budget_exhausted')):
        from .guides import resolve_guide_appearance_review
        metadata['inputValidation'] = input_report

        def save_appearance_repair(record):
            metadata['guideAppearanceRepair'] = record
            guide_indices = sorted({row['index'] for row in record.get('findings', [])
                                    if type(row.get('index')) is int})
            logging.getLogger('uvicorn.error').info('[guide-appearance] job=%s status=%s guides=%s force=%s',
                job['id'], record['status'], guide_indices, record['forced'])
            update(metadata=metadata, message='시작 가이드의 지정 외형을 확인·보정합니다.')

        async def repair_appearance_guides(findings):
            repaired, repaired_mode, repaired_input = await self._prepare_spatial_guides(
                job=job, owner=owner, reference=model_reference, asset_files=guide_assets if event_mode else asset_files,
                guide_directory=guide_directory, scene_prompt=options.get('scenePrompt', ''),
                generation_prompt=(generation_prompt if metadata.get('cameraReferenceFallback', {}).get('spatialInput')
                                   == 'first_frame' else options['prompt']), metadata=metadata, update=update,
                appearance_repairs=findings, wardrobe_bindings=bundle.get('wardrobeBindings'))
            if repaired_mode != mode or repaired_input != spatial_input:
                raise GuideError('외형 보정 중 참조 입력 방식이 변경되어 중단했습니다.')
            return repaired

        async def recheck_appearance_guides(repaired):
            revised_images = list(asset_files) if spatial_input == 'references' else []
            revised_images += [{'path': guide_directory/g['name'], 'role': 'composition',
                                'label': 'confirmed opening'} for g in repaired['guides']]
            _, reviewed = await validate_video_request(request, model=review_model, prompt=delivery['prompt'],
                user_prompt='', scene_prompt='', images=revised_images,
                reference=model_reference if sends_video else None, reference_rules=protected,
                directory=folder/'validation'/owner, prompt_limit=client.capabilities.assembly_prompt_limit,
                defer_length_check=True, assembled_delivery=True, cached=None, appearance_timeline=delivery.get('appearanceTimeline'),
                progress=lambda message: update(message=message))
            metadata['inputValidation'] = reviewed
            update(metadata=metadata)
            return reviewed

        bundle, input_report = await resolve_guide_appearance_review(
            report=input_report, images=review_images, bundle=bundle,
            timeline=delivery.get('appearanceTimeline'),
            input_format=(metadata.get('characterReferenceDelivery') or {}).get('requestedInput', spatial_input),
            time_scale=options['duration']/contract['duration'] if contract else 1,
            force=options.get('allowUnverifiedGuides') is True,
            previous=previous_appearance_repair,
            repair=repair_appearance_guides, recheck=recheck_appearance_guides,
            save=save_appearance_repair, check_owner=check_owner)
        metadata['spatialGuides'] = bundle

    if event_mode:
        # An input review may report appearance issues, but it cannot rewrite confirmed events.
        metadata.update(inputValidation=input_report, promptPolicyVersion=PROMPT_POLICY_VERSION,
            promptBudget={'scope': 'confirmed_event', 'limit': client.capabilities.assembly_prompt_limit,
                          'final': len(delivery['prompt'])})
        update(metadata=metadata, message='확정된 씬 연출과 참조 자료로 영상 생성을 준비합니다.')
        return await submit_prepared(self, job, owner, reference, update, SubmissionInputs(
            prepared={'prompt': delivery['prompt']}, model_reference=model_reference, sends_video=sends_video,
            comparison=None, mode=mode, spatial=spatial, spatial_input=spatial_input,
            separated=sends_video and model_reference != reference, asset_files=asset_files,
            bundle=bundle, guide_directory=guide_directory, capabilities=client.capabilities,
            generation_prompt=generation_prompt, scene_prompt=scene_prompt, metadata=metadata))
    correction_calls=0;correction_usage=[]
    submission_limit = client.capabilities.prompt_limit
    hailuo_budget = client.capabilities.prompt_profile == 'hailuo-03'
    def save(record):
        metadata['promptConsolidation']=record
        metadata['deliveryDiagnostics']={**diagnostics,'lengthCorrectionAICalls':correction_calls,
            'lengthCorrectionUsage':correction_usage,'inputConsistencyIssues':input_report.get('issues',[])}
        update(metadata=metadata)
    metadata['promptBudget']={'limit':client.capabilities.assembly_prompt_limit,'target':video_prompt_target(client.capabilities.assembly_prompt_limit, client.capabilities.prompt_target),
        'scope':'selected_delivery',
        'sections':diagnostics['sectionCharacters'],'finalCandidate':len(prompt),
        'beforeCompression':diagnostics.get('deliveryBudget',{}).get('beforeCharacters',len(delivery['prompt'])),
        'excessCharacters':max(0,len(prompt)-client.capabilities.assembly_prompt_limit)}
    if preflight := metadata.get('deliveryPreflight'):
        estimated = preflight.get('sections', {})
        measured = diagnostics['sectionCharacters']
        preflight['finalComparison'] = {
            'candidateCharacters': len(prompt),
            'sectionCharacterDelta': {key: measured.get(key, 0) - estimated.get(key, 0)
                                      for key in sorted(measured.keys() | estimated.keys())},
            'castAndVoice': 'final_direction',
            'contextSources': {key: len(value or '') for key, value in
                               (('userRequest', generation_prompt), ('scenePrompt', scene_prompt))},
            'boundAssetCount': len(metadata.get('executionAssetBindings') or ()),
        }
    if not hailuo_budget and len(prompt)>client.capabilities.assembly_prompt_limit:
        save({'status':'selected_delivery_exceeds_limit','promptCharacters':len(prompt),
            'limit':client.capabilities.assembly_prompt_limit,'excessCharacters':len(prompt)-client.capabilities.assembly_prompt_limit,
            'attempts':[],'sectionCharacters':diagnostics['sectionCharacters']})
        raise PromptLengthError(f"최종 전달 프롬프트 {len(prompt)}자, 한도 {client.capabilities.assembly_prompt_limit}자, "
            f"초과 {len(prompt)-client.capabilities.assembly_prompt_limit}자. 필수 연출은 삭제하지 않았습니다. promptBudget을 확인하세요.")
    verified_limit = (max(client.capabilities.assembly_prompt_limit, len(prompt)) if hailuo_budget
                      else client.capabilities.assembly_prompt_limit)
    fitted=await fit_video_prompt(prompt,request=None,model=review_model,
        max_length=verified_limit,required_texts=delivery['requiredLiterals'],
        protected_sections=protected,minimal_context=True,cached=metadata.get('promptConsolidation'),
        save=save,check_owner=check_owner,progress=lambda message:update(message=message))
    verify_delivery_prompt(contract,delivery,fitted['prompt'])
    prepared={'prompt':fitted['prompt'],'optimization':{'status':'python_selected_direction','aiCalls':0}}
    input_report['resolvedPrompt']=prepared['prompt']
    metadata.update(promptConsolidation=fitted,inputValidation=input_report,submittedPrompt=prepared['prompt'],
        promptPolicyVersion=PROMPT_POLICY_VERSION,promptOptimization=prepared['optimization'])
    metadata['deliveryDiagnostics']={**diagnostics,'finalCharacters':len(prepared['prompt']),
        'lengthCorrectionAICalls':correction_calls,'lengthCorrectionUsage':correction_usage,
        'inputConsistencyIssues':input_report.get('issues',[]),'fullInputPrompt':prepared['prompt']}
    metadata['promptBudget']={'limit':submission_limit,'target':video_prompt_target(submission_limit, client.capabilities.prompt_target),
        'scope':'selected_delivery',
        'sections':diagnostics['sectionCharacters'],'final':len(prepared['prompt']),
        'validation': 'local',
        'excessCharacters':max(0,len(prepared['prompt'])-submission_limit),
        'beforeCompression':metadata['promptBudget']['beforeCompression']}
    try:
        metadata['voiceDiagnostics']=build_voice_diagnostics(job['id'],options,direction,prepared['prompt'])
        metadata['voiceDiagnostics']['directionTransfer']=diagnostics['audioDirectionStatus']
    except Exception:pass
    from ..audio.voice_diagnostics import record_voice_trace
    record_voice_trace(job['id'],options,metadata,prepared['prompt'],stage='selected_delivery_ready')
    from ..storage.store import redact
    logging.getLogger('uvicorn.error').debug('[video-delivery] job=%s details=%s',job['id'],json.dumps(redact(metadata['deliveryDiagnostics']),ensure_ascii=False))
    logging.getLogger('uvicorn.error').info('[작업 %s] 전달 정보 선별 · 표본 %s/%s · 상태 변경 %s · %s/%s자 · 길이 보정 AI %s회',
        job['id'],diagnostics['selectedSamples'],diagnostics['totalSamples'],diagnostics['stateChanges'],
        len(prepared['prompt']),submission_limit,correction_calls)
    update(metadata=metadata,message='선별된 연출과 참조 미디어로 영상 생성을 준비합니다.')
    return await submit_prepared(self,job,owner,reference,update,SubmissionInputs(prepared=prepared,
        model_reference=model_reference,sends_video=sends_video,comparison=None,mode=mode,spatial=spatial,
        spatial_input=spatial_input,separated=sends_video and model_reference != reference,
        asset_files=asset_files,bundle=bundle,
        guide_directory=guide_directory,capabilities=client.capabilities,generation_prompt=generation_prompt,
        scene_prompt=scene_prompt,metadata=metadata))
