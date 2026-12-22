"""Starting guide generation, verification and permitted reference selection."""
import json
import logging
import re
import shutil
from pathlib import Path
from ..storage.video_paths import VideoJobPaths
from ..spatial.spatial_guides import GuideError, SpatialGuideBuilder, OpenAIGuideImageEditor
from ..scene.scene_flow import FIRST_SCENE_CONTINUITY, continuous_guides
from ..spatial.camera_reference import source_scene_reference
from ..scenario.scenario_snapshots import limit_scenario_frames
from ..policy.work_settings import video_analysis_model
from ..previs.previs_timeline import endpoint_guides, timeline_prompt
from ..policy.prompt_filter import apply_presentation_rules
from .results import LostLease
from ..spatial.guide_gate import (
    GATE_POLICY_VERSION, confirmed_guide_conflicts, guide_decision, guide_failure_summary, guide_gate_diagnostic,
)
from ..assets.asset_object_bindings import AssetObjectBindings, casting_role_order
from ..previs.previs_reference import opening_contract_prompt, derive_execution_object_links


def verified_guide_inputs(mode, spatial_input, guides, asset_count, image_limit):
    accepted = [guide for guide in guides if guide["status"] == "verified"]
    if len(accepted) == len(guides) and accepted:
        return mode, spatial_input, accepted
    if spatial_input == "first_last" and accepted and accepted[0]["index"] == 0:
        return mode, "first_frame", accepted
    if spatial_input != "references":
        accepted = accepted[: max(0, image_limit - asset_count)]
    if not accepted:
        mode = "video" if mode == "spatial_motion" else "images"
    return mode, "references", accepted


def opening_conflict_fallback(contract, bundle, assets, capabilities, *, comparison, mode='spatial',
                              spatial_input='references', reviewed_appearance=False):
    if mode == 'spatial' and spatial_input == 'first_frame':
        return None
    fallback_mode = 'video' if mode == 'spatial_motion' else 'images'
    if (not contract or comparison or not assets or fallback_mode not in capabilities.reference_modes
            or len(assets) > capabilities.reference_image_limit):
        return None
    opening = next((guide for guide in bundle['guides'] if guide.get('index') == 0 and guide.get('time') == 0), None)
    fields = confirmed_guide_conflicts(opening) if opening else []
    if opening and reviewed_appearance and 'APPEARANCE_CONFLICT' not in fields:
        fields.append('APPEARANCE_CONFLICT')
    if not fields:
        return None
    return {'status': 'delegated_to_video_model', 'fields': fields, 'excludedGuideIndices': [0],
            'usedInput': fallback_mode, 'source': 'video_input_review' if reviewed_appearance else 'opening_guide_verification'}


def use_opening_conflict_fallback(metadata, fallback, bundle, job_id, update):
    metadata['previsConflictFallback'] = fallback
    metadata.setdefault('guideGate', {})['status'] = fallback['status']
    metadata.setdefault('guidePolicy', {})['usedInput'] = fallback['usedInput']
    metadata.pop('characterReferenceDelivery', None)
    logging.getLogger('uvicorn.error').warning(
        '[guide-gate] job=%s 시작 프리비즈 충돌 · 영상 연출 위임 · %s',
        job_id, ', '.join(fallback['fields']))
    update(metadata=metadata, message='시작 참조의 불일치를 기록하고 해당 항목을 영상 모델에 위임합니다.')
    return {**bundle, 'guides': []}, fallback['usedInput'], 'references'


def prepare_storyboard_opening(self, job, directory):
    from ..movie_storyboard import storyboard_file

    link = job["options"]["storyboardFrame"]
    try:
        original, frame = storyboard_file(self.root, link["projectId"], link["boardId"], link["index"])
        if frame["sha256"] != link["sha256"]:
            raise ValueError("storyboard file changed after video intake")
        directory.mkdir(parents=True, exist_ok=True)
        path = self.service.archive.safe_path((directory / "spatial-0.png").relative_to(self.root))
        shutil.copyfile(original, path)
        self.service.archive.track(f"guide-{job['id']}-guides-spatial-0.png", path,
                                   created=job["created"], reuse_path=True)
    except (OSError, ValueError) as error:
        raise GuideError("선택한 콘티의 첫 프레임을 영상에 적용하지 못했습니다.") from error
    return {"guides": [{"index": 0, "time": 0, "name": path.name,
                        "status": "user_selected", "sha256": frame["sha256"]}],
            "mapping": {"entities": [], "cameraSummary": "Use the selected storyboard tile as the opening frame."},
            "source": "movie_storyboard"}


async def _prepare_spatial_guides(
    self,
    *,
    job,
    owner,
    reference,
    asset_files,
    guide_directory,
    scene_prompt,
    generation_prompt,
    appearance_repairs=None,
    wardrobe_bindings=None,
    metadata,
    update,
):
    options = job["options"]
    job_id = job["id"]
    mode = options.get("referenceMode", "video")
    spatial_input = options.get("spatialInput", "references")
    requested_spatial_input = spatial_input
    confirmed = metadata.get('executionContract')
    if confirmed and spatial_input == 'first_last':
        spatial_input = 'first_frame'
    from ..integrations.openai_accounts import openai_accounts

    api_key = await openai_accounts.resolve_openai_key(self.service.config.get("OPENAI_API_KEY"))
    capabilities = self.adapter_for(options).capabilities
    presentation = metadata.get("promptFilter", {}).get("generationRules", "")

    async def optimize_request(path, body):
        return await self._analysis_request(path, apply_presentation_rules(path, body, presentation))
    if not api_key:
        raise GuideError(
            "공간 가이드 생성에 OPENAI_API_KEY가 필요합니다. 기존 MP4 방식을 선택할 수 있습니다."
        )
    native = await self.native_scene_manifest(job["source"])
    if confirmed:
        metadata['executionObjectLinks'] = derive_execution_object_links(
            [s['id'] for s in confirmed['execution']['subjects']], native)

    def owner_check():
        if not self.store.heartbeat(job_id, owner=owner):
            raise LostLease()

    def progress(value):
        # Register derived guide files even when nobody opens their previews.
        for base in (
            guide_directory,
            guide_directory / "timeline",
            guide_directory / "candidates",
        ):
            for path in base.glob("*"):
                if (
                    path.is_file()
                    and not path.is_symlink()
                    and (
                        path.name == "manifest.json"
                        or re.fullmatch(
                            r"(?:layout|spatial)-[0-9]{1,2}\.png|(?:candidate|asset-part)-[0-9]{1,3}\.png",
                            path.name,
                        )
                    )
                ):
                    safe = self.service.archive.safe_path(path.relative_to(self.root))
                    key = f"guide-{job_id}-{base.name}-{path.name}"
                    self.service.archive.track(
                        key, safe, created=job["created"], reuse_path=True
                    )
        report = value.get("selection")
        if report and metadata.get("spatialSelectionLog") != report:
            logging.getLogger("uvicorn.error").info(
                "[spatial-scenes] job=%s selected=%s budget=%s scenes=%s",
                job_id,
                len(report["scenes"]),
                report["budget"],
                json.dumps(
                    [
                        {"time": scene["time"], "reasons": scene["reasons"]}
                        for scene in report["scenes"]
                    ],
                    ensure_ascii=False,
                ),
            )
            metadata["spatialSelectionLog"] = report
        metadata["spatialGuides"] = value
        if options.get("sceneFlowPolicy") == FIRST_SCENE_CONTINUITY and any(
            guide["index"] == 0 and guide["status"] == "excluded" for guide in value["guides"]
        ):
            update(metadata=metadata)
            logging.getLogger('uvicorn.error').warning('[spatial-guides] job=%s 첫 씬 검증 경고 · 생성된 이미지로 계속 진행', job_id)
        expected = 1 if confirmed else len(report["scenes"]) if report else options.get("spatialGuideCount", 3)
        verified = sum(item["status"] == "verified" for item in value["guides"])
        repairing = any(
            item["status"] == "invalid"
            or (item["status"] == "requesting" and item.get("generationAttempts", 0) > 1)
            for item in value["guides"]
        )
        if repairing:
            message = f"공간 가이드 검증 {verified}/{expected} · 구도 보정 중"
        else:
            message = f"공간 가이드 생성·검증 {verified}/{expected}"
        if options.get("previsTranscript"):
            message = message.replace("공간 가이드", "씬 참조 이미지"
                                      if options.get("sceneFlowPolicy") else "시작·종료 이미지")
        update(metadata=metadata, message=message)

    builder = SpatialGuideBuilder(
        optimize_request,
        OpenAIGuideImageEditor(
            api_key,
            model=self.service.config.get("SPATIAL_GUIDE_IMAGE_MODEL", "gpt-image-2"),
            transport=self.service.transport,
            presentation_rules=presentation,
        ),
        model=video_analysis_model(self.service, options),
        image_model=self.service.config.get("SPATIAL_GUIDE_IMAGE_MODEL", "gpt-image-2"),
    )
    scenario_guides = limit_scenario_frames(
        metadata.get("scenarioSnapshots", []), options.get("spatialGuideCount", 3),
    ) if spatial_input == "references" else []
    scenario_guides = [
        {key: scene[key] for key in ("index", "title", "fraction")} for scene in scenario_guides
    ]
    if options.get("sceneFlowPolicy") == FIRST_SCENE_CONTINUITY and scenario_guides:
        scenario_guides[0] = {**scenario_guides[0], "fraction": 0.0}
    camera_mp4 = options.get('cameraMp4Reference')
    if confirmed or camera_mp4:
        scenario_guides = [{'index':0, 'title':'Opening', 'fraction':0.0}] if spatial_input == 'references' else []
        metadata['guidePolicy'] = {'count':1, 'sourceTime':0.0, 'requestedInput':requested_spatial_input, 'usedInput':spatial_input}
    casting_reference = source_scene_reference(self.service, job["source"]) or {}
    casting_scope = casting_reference.get("sessionId") or casting_reference.get("sceneId") or json.dumps(job["source"], sort_keys=True)
    def reuse_lookup(fingerprint, policy):
        lookup = getattr(self.store, 'reusable_guides', None)
        if lookup is None:
            return []
        keys = ('id','role','label','appearance','intro','sourceObjectId','sourceObjectIds','purpose','characterLayout','bbox','sourceIndex')
        facts = lambda items:[{key:item.get(key) for key in keys} for item in items]
        candidates=(lookup(job['source'], fingerprint, policy,include_failed=True)
                    if options.get('allowUnverifiedGuides') is True else lookup(job['source'], fingerprint, policy))
        return [{**row, 'directory':self.service.archive.safe_path(
                    VideoJobPaths(self.root, row['jobId']).guides.relative_to(self.root))}
                for row in candidates
                if facts(row.get('assets',[]))==facts(asset_files)]
    authored_entrances = None
    if capabilities.direction_provider == 'wan' and options.get('scenarioDirection'):
        from .event_delivery import _production_source, event_opening_entrances
        story, latest = _production_source(options['scenarioDirection'], options.get('prompt', ''))
        authored_entrances = event_opening_entrances(story, latest, confirmed)
    from .event_delivery import is_event_job, validate_event_cast

    def validate_mapping_cast(mapped_bundle):
        from ..audio.audio_policy import scene_text_requirements
        from ..assets.character_direction import character_records

        validate_event_cast(options, confirmed, character_records(asset_files, mapped_bundle), asset_files,
                            job_id=job_id, text_requirements=scene_text_requirements(casting_reference))

    bundle = await builder.build(
        reference,
        asset_files,
        guide_directory,
        job_id=job_id,
        count=1 if confirmed else options.get("spatialGuideCount", 3),
        input_format=spatial_input,
        appearance_contract=(confirmed or {}).get("execution"),
        appearance_repairs=appearance_repairs,
        wardrobe_bindings=wardrobe_bindings,
        automatic_wardrobe=(metadata.get('automaticWardrobe') or {}).get('defaults'),
        casting_scope=casting_scope if confirmed and 'assetBindings' not in confirmed else None,
        casting_order=casting_role_order(confirmed["execution"]["subjects"], confirmed.get("samples", [])) if confirmed else None,
        brief="\n".join(dict.fromkeys((scene_prompt, generation_prompt))) + (
            "\n" + timeline_prompt(metadata["previsTranscript"]["plan"],
                                    metadata["previsTranscript"]["sourceDuration"],
                                    options["duration"], scene_flow_policy=options.get("sceneFlowPolicy"))
            if options.get("previsTranscript") else ""
        ),
        scene_manifest=native,
        execution_contract=confirmed,
        authored_entrances=authored_entrances,
        validate_cast=validate_mapping_cast if is_event_job(options, capabilities.provider) else None,
        reuse_lookup=reuse_lookup,
        binding_store=AssetObjectBindings(self.root / 'runtime/data/asset-object-bindings.sqlite3') if native or confirmed else None,
        binding_source=json.dumps(job['source'],sort_keys=True),
        progress=progress,
        check_owner=owner_check,
        selection='uniform' if confirmed or camera_mp4 else options.get("spatialGuideSelection", "uniform"),
        **({"scenario_frames": scenario_guides} if scenario_guides else {}),
        user_request=generation_prompt or scene_prompt,
        mapping_request="\n".join(dict.fromkeys((scene_prompt,generation_prompt))),
        opening_state=opening_contract_prompt(metadata.get('executionContract'), source_text=generation_prompt or scene_prompt) or
            next(iter(((source_scene_reference(self.service, job['source']) or {}).get('sceneDesign') or {}).get('scenes',[])),{}).get('description',''),
    )
    if not bundle.get('guides'):
        raise GuideError('공간 가이드가 생성되지 않아 영상 생성을 중단했습니다.')
    force_guides = options.get('allowUnverifiedGuides') is True
    fallback = opening_conflict_fallback(confirmed, bundle, asset_files, capabilities,
                                         comparison=options.get('identityComparison'), mode=mode,
                                         spatial_input=requested_spatial_input)
    opening_only = mode == 'spatial' and requested_spatial_input == 'first_frame'
    decisions, gate_records, forced_conflicts = [], [], []
    logger = logging.getLogger('uvicorn.error')
    for guide in bundle['guides']:
        image_available = bool(guide.get('name')) and (guide_directory / guide['name']).is_file()
        is_opening = opening_only and guide.get('index') == 0 and guide.get('time') == 0
        decision = guide_decision(guide, force=force_guides, image_available=image_available,
                                  opening_only=is_opening)
        if fallback and guide.get('index') in fallback['excludedGuideIndices']:
            decision = {'action': 'delegate', 'reason': ', '.join(fallback['fields'])}
        decisions.append((guide, decision))
        record = guide_gate_diagnostic(guide, decision, force=force_guides, image_available=image_available)
        gate_records.append(record)
        if decision['action'] == 'block':
            logger.warning('[guide-gate] job=%s · 영상 생성 차단 · index=%s · 사유=%s · %s',
                           job_id, guide.get('index'), decision['reason'],
                           guide_failure_summary(guide, decision['reason']))
        elif force_guides and decision['action'] == 'override' and guide_decision(
                guide, image_available=image_available, opening_only=is_opening)['action'] == 'block':
            forced_conflicts.append({'index': guide.get('index'), 'reason': decision['reason']})
        logger.debug('[guide-gate] job=%s 상세=%s', job_id, json.dumps(record, ensure_ascii=False))
    gate_context = {'policyVersion': GATE_POLICY_VERSION, 'decisions': gate_records}
    if fallback:
        metadata['guideGate'] = gate_context
        return use_opening_conflict_fallback(metadata, fallback, bundle, job_id, update)
    metadata.pop('previsConflictFallback', None)
    metadata['guideGate'] = {**gate_context, 'status': 'passed'}
    blocked = [{'index': guide.get('index'), 'reason': decision['reason'],
                'summary': guide_failure_summary(guide, decision['reason']),
                **({'diagnostic': guide['verificationDiagnostic']} if guide.get('verificationDiagnostic') else {})}
               for guide, decision in decisions if decision['action'] == 'block']
    if blocked:
        metadata['guideGate'] = {**gate_context, 'status': 'blocked', 'failures': blocked}
        update(metadata=metadata)
        summary = ' '.join(dict.fromkeys(failure['summary'] for failure in blocked))
        if any(guide.get('generationHttpStatus') == 401 for guide, decision in decisions
               if decision['action'] == 'block' and decision['reason'] == 'guide_image_unavailable'):
            retry = ' 설정된 OpenAI API 키를 확인한 뒤 다시 요청해 주세요.'
        else:
            retry = (' 가이드 결과를 확인한 후 강제 진행을 선택해 다시 요청할 수 있습니다.'
                     if all(failure['reason'] != 'guide_image_unavailable' for failure in blocked)
                     else ' 가이드 이미지를 다시 준비해 주세요.')
        raise GuideError(summary + ' 영상 생성을 중단했습니다.' + retry)
    overridden = [guide.get('index') for guide, decision in decisions if decision['action'] == 'override']
    if overridden:
        metadata['guideGate'] = {**gate_context, 'status': 'continued_with_warnings', 'indices': overridden,
                                'warnings': [{'index': guide.get('index'), 'reason': decision['reason'],
                                              'diagnostic': guide.get('verificationDiagnostic')}
                                             for guide, decision in decisions if decision['action'] == 'override']}
        if forced_conflicts:
            logger.warning('[spatial-guides] job=%s · 가이드 차단 조건에 강제 진행 적용 · %s',
                           job_id, json.dumps(forced_conflicts, ensure_ascii=False))
        update(metadata=metadata)
    if confirmed:
        accepted = list(bundle['guides'])
        if (len(accepted) != 1 or accepted[0].get('index') != 0 or
                type(accepted[0].get('time')) not in (int, float) or abs(accepted[0]['time']) > 1e-6 or
                not accepted[0].get('name') or not (guide_directory / accepted[0]['name']).is_file()):
            raise GuideError('확정 프리비즈에는 실제 0초 구도의 시작 이미지 1장이 필요합니다.')
        metadata['endpointQualityWarnings'] = [g['index'] for g in accepted if g.get('status') != 'verified']
    elif overridden:
        accepted = list(bundle['guides'])
        if not all(guide.get('name') and (guide_directory / guide['name']).is_file() for guide in accepted):
            raise GuideError('강제 진행할 공간 가이드 이미지가 없습니다.')
    elif options.get("sceneFlowPolicy") == FIRST_SCENE_CONTINUITY:
        try:
            accepted = continuous_guides(bundle["guides"])
        except ValueError as error:
            raise GuideError("첫 씬 기준 이미지를 검증하지 못했습니다. 후속 씬을 첫 장면으로 대체하지 않습니다.") from error
    elif options.get("previsTranscript"):
        try:
            accepted, warnings = endpoint_guides(bundle["guides"], input_format=spatial_input)
        except ValueError as error:
            raise GuideError("요청한 입력 이미지 준비가 완료되지 않았습니다.") from error
        if not all((guide_directory / guide["name"]).is_file() for guide in accepted):
            raise GuideError("시작·종료 이미지 파일을 찾을 수 없습니다.")
        metadata["endpointQualityWarnings"] = warnings
        if warnings:
            logger.debug(
                "[endpoint-guides] job=%s 보정 필요 indices=%s · 생성된 입력 이미지로 계속 진행",
                job_id, warnings,
            )
        update(metadata=metadata)
    else:
        mode, spatial_input, accepted = verified_guide_inputs(
            mode, spatial_input, bundle["guides"], len(asset_files),
            capabilities.reference_image_limit,
        )
    if len(accepted) < len(bundle["guides"]):
        metadata["guideFallback"] = {
            "requestedInput": requested_spatial_input,
            "usedInput": spatial_input if accepted else mode,
            "usedGuideIndices": [guide["index"] for guide in accepted],
            "excludedGuideIndices": [
                guide["index"] for guide in bundle["guides"] if guide not in accepted
            ],
        }
        logging.getLogger("uvicorn.error").info(
            "[spatial-guides] job=%s continuing with %d verified guides using %s",
            job_id,
            len(accepted),
            metadata["guideFallback"]["usedInput"],
        )
    bundle = {**bundle, "guides": accepted}
    if confirmed:
        spatial_input, reference_selection = select_character_reference_input(
            confirmed, bundle, asset_files, input_format=spatial_input, mode=mode,
            object_links=metadata.get('executionObjectLinks'))
        metadata['characterReferenceDelivery'] = reference_selection
        metadata['guidePolicy']['usedInput'] = spatial_input
        if reference_selection['action'] != 'unchanged':
            logging.getLogger('uvicorn.error').info(
                '[character-reference] job=%s action=%s input=%s later=%s images=%s reason=%s',
                job_id, reference_selection['action'], spatial_input, reference_selection['laterObjects'],
                reference_selection.get('imageCount'), reference_selection['reason'])
        update(metadata=metadata)
    return bundle, mode, spatial_input


def guide_appearance_repairs(report, images, bundle, timeline, *, time_scale=1):
    """Use only explicit, source-matched attribute findings for actual guide images."""
    from pathlib import Path
    findings = report.get('imageCorrections', [])
    if not isinstance(findings, list) or report.get('imageCorrectionStatus') != 'reported':
        return []
    result, seen = [], set()
    for finding in findings:
        if not isinstance(finding, dict):
            continue
        number = finding.get('imageIndex')
        if type(number) is not int or not 1 <= number <= len(images):
            continue
        image = images[number-1]
        if image.get('role') != 'composition' or not image.get('path'):
            continue
        matched = [g for g in bundle.get('guides', []) if g.get('name') == Path(image['path']).name]
        if len(matched) != 1:
            continue
        guide = matched[0]
        time = guide.get('time', 0)*time_scale
        scenes = [s for s in (timeline or {}).get('scenes', []) if s['time'][0] <= time < s['time'][1]]
        if len(scenes) != 1:
            continue
        assigned = [o for o in scenes[0]['objects'] if o['object'] == finding.get('objectId')]
        states = [s for s in (timeline or {}).get('states', [])
                  if len(assigned) == 1 and s['id'] == assigned[0]['state'] and s['object'] == finding.get('objectId')]
        if len(states) == 1 and states[0].get('appearanceAuthority') == 'registered_asset':
            continue
        attribute = finding.get('attribute')
        expected, observed = finding.get('expected'), finding.get('observed')
        if (not isinstance(attribute, str) or attribute == 'identityReference' or len(states) != 1
                or not isinstance(expected, str) or not expected.strip()
                or not isinstance(observed, str) or not observed.strip() or expected == observed
                or states[0].get('appearance', {}).get(attribute) != expected):
            continue
        key = (guide['index'], finding['objectId'], attribute)
        if key not in seen:
            seen.add(key)
            result.append({'index': guide['index'], **{k: finding[k] for k in
                          ('objectId', 'attribute', 'expected', 'observed')}})
    return result


async def resolve_guide_appearance_review(*, report, images, bundle, timeline, input_format,
                                        force, repair, recheck, save, check_owner, time_scale=1, previous=None):
    """Repair only selected stills, sharing the builder's persisted attempt budget."""
    from ..spatial.spatial_guides import ENDPOINT_GENERATION_ATTEMPTS, GUIDE_GENERATION_ATTEMPTS
    from .validation import exclude_linked_asset_corrections
    report = exclude_linked_asset_corrections(report, timeline)
    limit = ENDPOINT_GENERATION_ATTEMPTS if input_format in ('first_frame', 'first_last') else GUIDE_GENERATION_ATTEMPTS
    if limit <= 1:
        save({'status': 'disabled', 'reason': 'image_regeneration_disabled',
              'findings': guide_appearance_repairs(report, images, bundle, timeline, time_scale=time_scale),
              'reportedFindings': report.get('imageCorrections', []), 'forced': bool(force)})
        return bundle, report
    excluded = report.get('appearanceReviewExclusions', [])
    if (previous and previous.get('findings') and excluded
            and all(row.get('objectId') in excluded for row in previous['findings'])):
        save({'status': 'skipped_registered_assets', 'findings': [],
              'excludedObjectIds': excluded, 'previous': previous, 'forced': bool(force)})
        previous = None
    if previous and previous.get('status') in ('repairing', 'rechecking', 'failed', 'unresolved'):
        check_owner()
        record = dict(previous, forced=bool(force))
        clean = (report.get('status') not in (None, 'unavailable')
                 and report.get('imageCorrectionStatus') == 'reported' and not report.get('imageCorrections'))
        record['status'] = 'resolved' if clean else 'unresolved'
        record['reason'] = 'resume_recheck_passed' if clean else 'previous_appearance_attempt_unconfirmed'
        save(record)
        if not clean:
            if not force:
                raise GuideError('이전 가이드 외형 보정의 완료를 확인하지 못했습니다. 중복 생성하지 않습니다. 확인 후 강제 진행을 선택할 수 있습니다.')
            report['status'] = 'issues_found'
            report.setdefault('issues', []).append('이전 가이드 외형 보정이 미확인 상태입니다.')
        return bundle, report
    findings = guide_appearance_repairs(report, images, bundle, timeline, time_scale=time_scale)
    if not findings:
        if report.get('imageCorrections') and report.get('imageCorrectionStatus') == 'reported':
            save({'status': 'unverified', 'reason': 'appearance_correction_target_unconfirmed',
                  'findings': [], 'reportedFindings': report['imageCorrections'], 'forced': bool(force)})
            if not force:
                raise GuideError('가이드 외형 불일치의 대상·요구값을 확정하지 못했습니다. 확인 후 강제 진행을 선택할 수 있습니다.')
        return bundle, report
    limit = ENDPOINT_GENERATION_ATTEMPTS if input_format in ('first_frame', 'first_last') else GUIDE_GENERATION_ATTEMPTS
    targets = [g for g in bundle['guides'] if any(r['index'] == g['index'] for r in findings)]
    record = {'status': 'pending', 'findings': findings, 'generationLimit': limit,
              'generationAttempts': {str(g['index']): g.get('generationAttempts', 0) for g in targets},
              'forced': bool(force)}
    check_owner()
    if any(g.get('generationAttempts', limit) >= limit for g in targets):
        record['status'] = 'budget_exhausted'
        save(record)
        if force:
            return bundle, report
        raise GuideError('시작 가이드의 사용자 지정 외형이 일치하지 않고 보정 횟수가 소진됐습니다. 확인 후 강제 진행을 선택할 수 있습니다.')
    record['status'] = 'repairing'
    save(record)
    try:
        bundle = await repair(findings)
        check_owner()
        record['generationAttemptsAfter'] = {str(g['index']): g.get('generationAttempts', 0)
                                             for g in bundle['guides'] if any(r['index'] == g['index'] for r in findings)}
        record['status'] = 'rechecking'
        save(record)
        updated = exclude_linked_asset_corrections(await recheck(bundle), timeline)
        record['recheck'] = {'status': updated.get('status'),
                             'imageCorrectionStatus': updated.get('imageCorrectionStatus'),
                             'findings': updated.get('imageCorrections', [])}
        remaining = guide_appearance_repairs(updated, images, bundle, timeline, time_scale=time_scale)
        confirmed = (updated.get('status') not in ('unavailable', None)
                     and updated.get('imageCorrectionStatus') == 'reported'
                     and not updated.get('imageCorrections') and not remaining)
        record['status'] = 'resolved' if confirmed else 'unresolved'
        if not confirmed:
            updated['modelStatus'] = updated.get('status')
            updated['status'] = 'unavailable' if updated.get('status') == 'unavailable' else 'issues_found'
            updated.setdefault('issues', []).append('시작 가이드 외형 보정이 아직 확인되지 않았습니다.')
        save(record)
        if not confirmed and not force:
            raise GuideError('시작 가이드의 사용자 지정 외형 보정 결과를 확인하지 못했습니다. 결과 확인 후 강제 진행을 선택할 수 있습니다.')
        updated['priorAppearanceFindings'] = findings
        return bundle, updated
    except Exception:
        if record['status'] not in ('resolved', 'unresolved'):
            record['status'] = 'failed'
            save(record)
        raise


def select_character_reference_input(contract, bundle, assets, *, input_format, mode, object_links=None):
    """Record later cast without replacing the explicitly selected starting frame."""
    report = {'policyVersion': 'preserve-opening-frame-v2', 'requestedInput': input_format,
              'usedInput': input_format, 'action': 'unchanged', 'reason': 'not_required',
              'laterObjects': [], 'referenceImages': [], 'firstFrameGuaranteed': input_format == 'first_frame'}
    if not contract or mode != 'spatial' or input_format != 'first_frame':
        return input_format, report
    opening_guides = [g for g in (bundle or {}).get('guides', []) if g.get('index') == 0 and g.get('time') == 0]
    if len(opening_guides) != 1 or len(bundle.get('guides', [])) != 1:
        report['reason'] = 'opening_guide_unconfirmed'
        return input_format, report
    subjects = {s['id']: s for s in contract.get('execution', {}).get('subjects', [])}
    samples = contract.get('samples', [])
    openings = [s for s in samples if s.get('time') == 0]
    if len(openings) != 1:
        report['reason'] = 'opening_measurement_missing'
        return input_format, report
    opening = {s['id']: s for s in openings[0].get('subjects', [])}
    parts = bundle.get('assetParts') or [{'sourceIndex': i} for i in range(1, len(assets)+1)]
    entities = bundle.get('mapping', {}).get('entities', [])
    rows = []
    for index, asset in enumerate(assets, 1):
        matched = [e for e in entities if any(type(i) is int and 0 < i <= len(parts)
                    and parts[i-1].get('sourceIndex') == index for i in e.get('assetIndices', []))]
        roots = list(dict.fromkeys((object_links or {}).get(i, i) for e in matched
                    for i in (e.get('executionObjectIds') or e.get('sourceObjectIds') or [])))
        rows.append({'imageIndex': index, 'assetId': asset.get('id'), 'role': asset.get('role'),
                     'objectIds': roots if len(matched) == 1 and len(roots) == 1 and roots[0] in subjects else []})
    report['referenceImages'] = rows
    for row in rows:
        roots = row['objectIds']
        if (row['role'] != 'character' or len(roots) != 1 or subjects[roots[0]].get('kind') != 'human'
                or sum(roots == r['objectIds'] for r in rows) != 1):
            continue
        ident = roots[0]
        entity = next(e for e in entities if any(type(i) is int and 0 < i <= len(parts)
                        and parts[i-1].get('sourceIndex') == row['imageIndex'] for i in e.get('assetIndices', [])))
        observations = [f for f in entity.get('frames', []) if f.get('index') == 0]
        measured = opening.get(ident, {})
        absent = any(measured.get(k) is False for k in ('rendered', 'inFront', 'intersectsFrame'))
        if len(observations) != 1 or observations[0].get('visible') is not False or not absent:
            continue
        for sample in samples:
            time = sample.get('time')
            if type(time) not in (int, float) or not 0 < time <= contract.get('duration', 0):
                continue
            visible = [s for s in sample.get('subjects', []) if s.get('id') == ident
                       and all(s.get(k) is True for k in ('rendered', 'inFront', 'intersectsFrame'))
                       and (s.get('headVisible') is True or s.get('visible') is True)]
            if len(visible) == 1:
                report['laterObjects'].append(ident)
                break
    if report['laterObjects']:
        report.update(action='preserve_first_frame', reason='first_frame_takes_priority',
                      imageCount=1, lateAssetImageDelivery='unavailable_in_first_frame')
    return input_format, report
