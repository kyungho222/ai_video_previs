"""Starting guide generation, verification and permitted reference selection."""
import json
import logging
import re
from ..spatial_guides import GuideError, SpatialGuideBuilder, OpenAIGuideImageEditor
from ..scene_flow import FIRST_SCENE_CONTINUITY, continuous_guides
from ..camera_reference import source_scene_reference
from ..scenario_snapshots import limit_scenario_frames
from ..work_settings import video_analysis_model
from ..previs_timeline import endpoint_guides, timeline_prompt
from ..prompt_filter import apply_presentation_rules
from .results import LostLease
from ..guide_gate import guide_decision, guide_gate_diagnostic, GATE_POLICY_VERSION
from ..asset_object_bindings import AssetObjectBindings
from ..previs_reference import opening_contract_prompt, derive_execution_object_links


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
    api_key = self.service.config.get("OPENAI_API_KEY")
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
    if confirmed:
        scenario_guides = [{'index':0, 'title':'Confirmed opening', 'fraction':0.0}] if spatial_input == 'references' else []
        metadata['guidePolicy'] = {'count':1, 'sourceTime':0.0, 'requestedInput':requested_spatial_input, 'usedInput':spatial_input}
    bundle = await builder.build(
        reference,
        asset_files,
        guide_directory,
        job_id=job_id,
        count=1 if confirmed else options.get("spatialGuideCount", 3),
        input_format=spatial_input,
        brief="\n".join(dict.fromkeys((scene_prompt, generation_prompt))) + (
            "\n" + timeline_prompt(metadata["previsTranscript"]["plan"],
                                    metadata["previsTranscript"]["sourceDuration"],
                                    options["duration"], scene_flow_policy=options.get("sceneFlowPolicy"))
            if options.get("previsTranscript") else ""
        ),
        scene_manifest=native,
        execution_contract=confirmed,
        binding_store=AssetObjectBindings(self.root / 'runtime/data/asset-object-bindings.sqlite3') if native else None,
        binding_source=json.dumps(job['source'],sort_keys=True),
        progress=progress,
        check_owner=owner_check,
        selection='uniform' if confirmed else options.get("spatialGuideSelection", "uniform"),
        **({"scenario_frames": scenario_guides} if scenario_guides else {}),
        mapping_request="\n".join(dict.fromkeys((scene_prompt,generation_prompt))),
        opening_state=opening_contract_prompt(metadata.get('executionContract')) or
            next(iter(((source_scene_reference(self.service, job['source']) or {}).get('sceneDesign') or {}).get('scenes',[])),{}).get('description',''),
    )
    if not bundle.get('guides'):
        raise GuideError('공간 가이드가 생성되지 않아 영상 생성을 중단했습니다.')
    force_guides = options.get('allowUnverifiedGuides') is True
    decisions, gate_records = [], []
    for guide in bundle['guides']:
        image_available = bool(guide.get('name')) and (guide_directory / guide['name']).is_file()
        decision = guide_decision(guide, force=force_guides, image_available=image_available)
        decisions.append((guide, decision))
        record = guide_gate_diagnostic(guide, decision, force=force_guides, image_available=image_available)
        gate_records.append(record)
        logging.getLogger('uvicorn.error').info('[guide-gate] job=%s %s', job_id,
                                               json.dumps(record, ensure_ascii=False))
    gate_context = {'policyVersion': GATE_POLICY_VERSION, 'decisions': gate_records}
    metadata['guideGate'] = {**gate_context, 'status': 'passed'}
    blocked = [{'index': guide.get('index'), 'reason': decision['reason'],
                **({'diagnostic': guide['verificationDiagnostic']} if guide.get('verificationDiagnostic') else {})}
               for guide, decision in decisions if decision['action'] == 'block']
    if blocked:
        metadata['guideGate'] = {**gate_context, 'status': 'blocked', 'failures': blocked}
        update(metadata=metadata)
        raise GuideError('공간 가이드 검증에 실패해 영상 생성을 중단했습니다. '
                         '결과를 확인한 후 강제 진행을 선택해 다시 요청할 수 있습니다. '
                         + json.dumps(blocked, ensure_ascii=False))
    overridden = [guide.get('index') for guide, decision in decisions if decision['action'] == 'override']
    if overridden:
        metadata['guideGate'] = {**gate_context, 'status': 'continued_with_warnings', 'indices': overridden,
                                'warnings': [{'index': guide.get('index'), 'reason': decision['reason'],
                                              'diagnostic': guide.get('verificationDiagnostic')}
                                             for guide, decision in decisions if decision['action'] == 'override']}
        logging.getLogger('uvicorn.error').warning('[spatial-guides] job=%s 검증 조건 미달 · 경고 기록 후 계속 진행 indices=%s', job_id, overridden)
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
            logging.getLogger("uvicorn.error").info(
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
    return bundle, mode, spatial_input
