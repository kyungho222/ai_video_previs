"""Poll existing provider jobs, review outputs and publish completed videos."""

import asyncio
import json
import logging
import time

from fastapi import HTTPException
from .errors import AssetError, TemporaryVideoDnsError, VideoError, VideoGenerationRejected
from ..policy.aspect import CUSTOM_OUTPUT_ASPECTS
from .output_aspect import crop_completed_video
from ..storage.video_paths import VideoJobPaths
from .adapters.replicate import HAILUO_MODEL, hailuo_billing_usage

from .validation import continuity_boundaries, validate_video_result
from .submission_diagnostics import log_unreferenced_object_review
from ..usage.ai_usage import TERMINAL_VIDEO_STATES, report_usage, usage_row
from ..usage.usage_registration import record_video_usage
from ..policy.work_settings import shortform_text_model
from ..integrations.model_client import shortform_text_available
from ..audio.bgm import (inspect_audio_activity, inspect_native_audio, keep_audio_in_windows,
                         mix_background_music, remove_native_audio)
from ..spatial.camera_reference import source_scene_reference
from ..previs.previs_timeline import bind_source_identity


TERMINAL = ("completed", "failed")


class LostLease(Exception):
    pass


async def download_provider_result(client, url, target, *, job_id, owns_job):
    """Retry a transient DNS failure on the existing provider result."""
    delay = 0
    while True:
        try:
            return await client.download(url, target, max_bytes=500 * 1024 * 1024)
        except TemporaryVideoDnsError as error:
            if delay == 0:
                logging.getLogger('uvicorn.error').info(
                    '[video-download] 작업 %s · DNS 일시 오류 · 기존 결과 즉시 재시도 · %s', job_id, error,
                )
            else:
                await asyncio.sleep(delay)
            if not owns_job():
                raise LostLease()
            delay = min(5, max(1, delay * 2))


def finalize_video_usage(self, job_id):
    """Publish one receipt per model only after the local video job is terminal."""
    record_video_usage(self, job_id)


async def finish_video_audio(candidate, assets, options, *, voice_expected=False, dialogue_windows=None,
                             job_id=None, audio_source='provider_result', wan_control=None):
    voice_enabled = options.get("voiceEnabled")
    native_audio = await inspect_native_audio(candidate) if voice_enabled is not None or dialogue_windows is not None else None
    native_activity = await inspect_audio_activity(candidate, dialogue_windows) if native_audio and dialogue_windows is not None else None
    mute_action = 'none'
    if (voice_enabled is False or wan_control == "silent") and native_audio:
        await remove_native_audio(candidate)
        mute_action = 'remove_track'
    elif wan_control == "dialogue_windows" and native_audio and dialogue_windows:
        await keep_audio_in_windows(candidate, dialogue_windows)
        mute_action = 'mute_outside_windows'
    mix_music = options.get("audioMode") == "bgm"
    if mix_music:
        await mix_background_music(candidate, assets, options["audioAssets"],
                                   mix_mode=options.get("audioMixMode", "sequential"))
    if voice_enabled is None and dialogue_windows is None:
        return None
    music_enabled = options.get("musicEnabled", False)
    audio_changed = mute_action != 'none' or mix_music
    final_audio = await inspect_native_audio(candidate) if audio_changed else native_audio
    final_activity = native_activity
    if audio_changed:
        final_activity = (await inspect_audio_activity(candidate, dialogue_windows)
                          if final_audio and dialogue_windows is not None else None)
    issues = []
    if music_enabled and not final_audio:
        issues.append("soundtrack_missing")
    if voice_enabled and voice_expected and not native_audio:
        issues.append("voice_track_missing")
    if not voice_enabled and not music_enabled and final_audio:
        issues.append("unexpected_audio_track")
    logger = logging.getLogger('uvicorn.error')
    if dialogue_windows is not None or issues:
        before = native_activity or {'status': 'no_track'}
        after = final_activity or {'status': 'no_track'}
        detail = {
            'source': audio_source, 'allowedWindows': dialogue_windows, 'nativeTrack': native_audio,
            'finalTrack': final_audio, 'muteAction': mute_action, 'mixedBgm': mix_music,
            'before': before, 'after': after,
        }
        problems = {
            'soundtrack_missing': '요청된 사운드트랙 누락',
            'voice_track_missing': '발화가 필요한 영상의 원본 오디오 트랙 누락',
            'unexpected_audio_track': '오디오 비활성 요청에 최종 트랙이 남음',
        }
        reasons = [problems[issue] for issue in issues]
        measurement_errors = dict.fromkeys(str(activity.get('reason') or 'unknown')
                                          for activity in (before, after) if activity['status'] == 'unavailable')
        reasons.extend(f'오디오 에너지 측정 실패({reason})' for reason in measurement_errors)
        if reasons:
            logger.warning('[video-audio-timing] job=%s · %s · 상세=%s', job_id or '-',
                           ' · '.join(reasons), json.dumps(detail, ensure_ascii=False))
        else:
            first = after.get('firstActivity')
            action = {'remove_track': '원본 트랙 제거',
                      'mute_outside_windows': '확정 발화 구간만 유지'}.get(mute_action, '원본 오디오 유지')
            if mix_music:
                action += '·배경음 합성'
            logger.info('[video-audio-timing] job=%s · %s · 허용 발화 구간 %d개 · 첫 소리 %s · 구간 밖 소리 %d건 · 에너지 측정(환경음 포함)',
                        job_id or '-', action, len(dialogue_windows or ()),
                        f'{first:g}초' if first is not None else '없음', after.get('outsideDialogueCount', 0))
            if logger.isEnabledFor(logging.DEBUG):
                logger.debug('[video-audio-timing] job=%s · 상세=%s', job_id or '-',
                             json.dumps(detail, ensure_ascii=False))
    return {
        "status": "issues_found" if issues else "track_checked",
        "voiceEnabled": voice_enabled, "musicEnabled": music_enabled,
        "nativeAudioTrack": native_audio, "finalAudioTrack": final_audio,
        "nativeAudioRemoved": mute_action == "remove_track",
        **({"wanAudioControl": wan_control} if wan_control else {}),
        **({"dialogueAudioWindows": dialogue_windows} if dialogue_windows is not None else {}),
        **({"audioTimingEvidence": {'source': audio_source, 'muteAction': mute_action,
                                    'before': native_activity or {'status': 'no_track'},
                                    'after': final_activity or {'status': 'no_track'}}}
           if dialogue_windows is not None else {}),
        "voiceContent": "not_assessed" if voice_enabled and wan_control != "silent" else "disabled",
        "generatedMusic": "not_assessed" if voice_enabled else "disabled",
        "lipSync": "not_assessed", "issues": issues,
    }


async def finish_output_aspect(self, job, candidate, update):
    aspect = job['options'].get('aspect')
    if aspect not in CUSTOM_OUTPUT_ASPECTS:
        return
    update(message='요청한 화면 비율로 완성 영상을 자릅니다.')
    crop = await asyncio.to_thread(crop_completed_video, candidate, aspect)
    metadata = self.store.get(job['id'])['metadata']
    update(metadata={**metadata, 'outputRatio': aspect, 'outputCrop': crop})
    logging.getLogger('uvicorn.error').info(
        '[video-aspect] 작업 %s · 모델 비율 %s · 최종 %s (%d×%d)',
        job['id'], metadata.get('providerAspectRatio', '-'), aspect, crop['width'], crop['height'],
    )


async def _review_completed_video(self, job, owner, reference, candidate, folder, update):
    job_id = job["id"]
    options = job["options"]
    analysis_available = shortform_text_available(self.service.config.get("OPENAI_API_KEY"))
    review_model = shortform_text_model()
    optimize_request = self._analysis_request
    update(message="생성 영상의 외형·배치·카메라·동작을 표본 검증합니다.")
    current = self.store.get(job_id)
    output_images = []
    missing_assets = []
    omitted_wardrobe = {row.get('assetId') for row in current['metadata'].get('omittedWardrobeReferences', ())
                        if row.get('assetId')}
    for asset in options.get("assets", []):
        if asset['id'] in omitted_wardrobe:
            continue
        try:
            asset_info, asset_path = self.assets.get(asset["id"])
            output_images.append({**asset_info, "path": asset_path})
        except (AssetError, FileNotFoundError, OSError):
            missing_assets.append(asset["id"])
    reference_path = reference if reference.is_file() else None
    if reference_path is None:
        try:
            stored_source = self.source(current["source"])
            if "path" in stored_source:
                reference_path = stored_source["path"]
        except (HTTPException, VideoError, OSError):
            pass
    reference_error = None
    if reference_path is not None and current['metadata'].get('sourceIdentity'):
        try:
            await asyncio.to_thread(bind_source_identity, current['source'], reference_path, current['metadata']['sourceIdentity'])
        except (VideoError, OSError, ValueError) as error:
            reference_error = str(error)
            reference_path = None
    transcript = current["metadata"].get("previsTranscript") or {}
    source_duration = transcript.get("sourceDuration") or options["duration"]
    critical_moments = [
        {**moment, "time": moment["time"] * options["duration"] / source_duration}
        for moment in transcript.get("plan", {}).get("criticalMoments", [])
    ]
    delivery = current['metadata'].get('deliveryDirection') or {}
    event_review = delivery.get('timingMode') == 'event'
    contract = current['metadata'].get('executionContract')
    segments = (current['metadata'].get('segmentedDelivery') or {}).get('parts', ())
    event_pairs = continuity_boundaries(contract, options['duration'],
        segment_starts=[part['start'] for part in segments[1:]]) if event_review else None
    output_report = await validate_video_result(
        optimize_request if analysis_available else None,
        model=review_model,
        result=candidate,
        reference=None if event_review else reference_path,
        images=output_images,
        directory=folder / "validation" / owner,
        user_prompt=delivery["prompt"] if event_review else options["prompt"],
        scene_prompt=options.get("scenePrompt", ""),
        submitted_prompt=current["metadata"].get("submittedPrompt", ""),
        cached=current["metadata"].get("outputValidation"),
        critical_moments=[] if event_review else critical_moments,
        scene_flow_policy="authored_events" if event_review else options.get("sceneFlowPolicy"),
        character_direction={key: current["metadata"]["characterDirection"][key]
                             for key in ("status", "cast", "plan")}
                            if current["metadata"].get("characterDirection") else None,
        execution_contract=None if event_review else contract,
        event_boundary_pairs=event_pairs,
        output_duration=options['duration'],
        appearance_timeline=delivery.get('appearanceTimeline'),
        audio_timing=current["metadata"].get("audioDelivery"),
    )
    audio_delivery = current["metadata"].get("audioDelivery")
    if audio_delivery:
        output_report["audioVerification"] = audio_delivery
    if missing_assets:
        output_report["missingAssetIds"] = missing_assets
        if output_report["status"] == "passed":
            output_report["status"] = "incomplete"
    if reference_error:
        output_report['referenceIntegrityError'] = reference_error
        if output_report['status'] == 'passed':
            output_report['status'] = 'incomplete'
    request_compliance = {
        'status': ('violated' if output_report['status']=='issues_found' else
                   'matched_samples' if output_report['status']=='passed' else 'unverified'),
        'scope': 'sampled_visual_requirements',
        'checks': {c['category']: c['status'] for c in output_report['checks']},
        'issues': [c for c in output_report['checks'] if c['status']=='issue'],
        'audio': (output_report.get('audioVerification') or {}).get('status', 'not_assessed'),
    }
    if event_pairs:
        request_compliance['boundaryContinuity'] = output_report['boundaryContinuity']['status']
    source_conflicts=(current['metadata'].get('deliveryDiagnostics') or {}).get('conflicts') or []
    if source_conflicts:
        request_compliance['sourceConflicts']=source_conflicts
        request_compliance['sourceContractStatus']='requires_review'
        if request_compliance['status']=='matched_samples':
            request_compliance['status']='unverified'
    update(metadata={**current["metadata"], "outputValidation": output_report,
                     'generationOutcome': 'succeeded',
                     'requestCompliance': request_compliance,
                     'directionCompliance': output_report.get('directionCompliance', {'status':'unverified'})})
    compliance = output_report.get('directionCompliance') or {}
    reasons = list(compliance.get('incompleteReasons') or [])
    reasons += [row['reason'] for row in compliance.get('unknown', []) if row.get('reason')]
    if compliance.get('reason'):
        reasons.append(compliance['reason'])
    if missing_assets:
        reasons.append('reference_assets_missing')
    if reference_error:
        reasons.append('reference_integrity_failed')
    reasons += ['visual_check_unknown'] if any(c.get('status')=='unknown' for c in output_report['checks']) else []
    reasons = list(dict.fromkeys(reasons))
    coverage = compliance.get('coverageDetails') or {}
    parts = [f"output={output_report['status']}", f"direction={compliance.get('status', 'unverified')}"]
    if request_compliance['status'] != compliance.get('status', 'unverified'):
        parts.append(f"request={request_compliance['status']}")
    for label, actual, expected in (('frames', 'comparedFrames', 'requiredFrames'),
                                    ('shots', 'coveredShots', 'requiredShots')):
        if actual in coverage and expected in coverage:
            parts.append(f'{label}={coverage[actual]}/{coverage[expected]}')
    issues = list(dict.fromkeys(check['category'] for check in request_compliance['issues']))
    if issues:
        parts.append('issues=' + ','.join(issues))
    if reasons:
        parts.append('reasons=' + ','.join(reasons))
    if output_report.get('error'):
        parts.append('review_error=yes')
    parts.append(f"audio={request_compliance['audio']}")
    logger = logging.getLogger('uvicorn.error')
    logger.info('[video-validation] job=%s %s', job_id, ' '.join(parts))
    if event_pairs:
        boundary = output_report['boundaryContinuity']
        logger.info('[video-boundary-review] 작업 %s · 판정=%s · 경계 %d개 · 문제 %s',
                    job_id, boundary['status'], len(boundary['checks']),
                    ', '.join(f"{issue['time']:g}초" for issue in boundary['issues']) or '없음')
    log_unreferenced_object_review(job_id, current['metadata'].get('submittedPrompt') or '',
                                   output_report['checks'])
    if logger.isEnabledFor(logging.DEBUG):
        logger.debug('[video-validation-details] job=%s evidence=%s findings=%s', job_id,
                     json.dumps({'reasons': reasons, 'coverage': coverage,
                                 'error': output_report.get('error')}, ensure_ascii=False),
                     json.dumps(output_report['checks'], ensure_ascii=False))


async def _wait_for_result(self, job, owner, reference, candidate, folder, update):
    job_id = job["id"]
    options = job["options"]
    client = self.adapter_for(options)
    deadline = time.monotonic() + 1200

    def save_usage(row):
        source_id = job.get('source', {}).get('jobId')
        try:
            source = self.service.usage_history.get(source_id) if source_id else None
            source = source or source_scene_reference(self.service, job.get('source', {})) or {}
            row = {**row, 'session_id': source.get('sessionId')}

        except Exception as error:
            logging.getLogger('uvicorn.error').warning(
                '[사용량 DB] 영상 연결 정보 확인 실패 · job=%s · %s', job_id, type(error).__name__)
        metadata = self.store.get(job_id)["metadata"]
        rows = [item for item in metadata.get("ai_usage", []) if item.get("id") != row.get("id")]
        update(metadata={**metadata, "ai_usage": [*rows, row]})

    while True:
        result = await client.poll(job["provider_id"], options["region"])
        state = result.get("task_status")
        if state in TERMINAL_VIDEO_STATES:
            provider = client.capabilities.provider
            model = client.capabilities.model
            metering = result.get("_usage")
            if provider == "replicate_video" and model == HAILUO_MODEL and state == "SUCCEEDED":
                delivery = job["metadata"].get("referenceDelivery") or {}
                reference_seconds = delivery.get("referenceVideoDurationSeconds")
                if delivery.get("referenceVideoSent") is False:
                    reference_seconds = 0
                metering = hailuo_billing_usage(
                    metering, duration=options["duration"], resolution=options["resolution"],
                    reference_seconds=reference_seconds,
                )
            report_usage(save_usage, usage_row(
                "dashscope" if provider == "wan" else provider, model,
                {"usage": metering}, video=True,
                job_id=job_id, provider_request_id=result.get("_request_id") or job["provider_id"],
                video_task_id=(job["provider_id"] if job["metadata"].get("videoGenerationRetry")
                               and not job["metadata"].get("videoModelFallback") else None),
                status=state.lower(), error_code=result.get("code"), latency_ms=result.get("_latency_ms"),
            ))
        if state == "SUCCEEDED":
            update(state="downloading", message="완성된 영상을 저장합니다.")
            url = result.get("video_url")
            if not isinstance(url, str):
                raise VideoError("영상 결과 영상 주소가 비어 있습니다.")
            await download_provider_result(
                client, url, candidate, job_id=job_id,
                owns_job=lambda: self.store.heartbeat(job_id, owner=owner),
            )
            metadata = self.store.get(job_id)["metadata"]
            voice = metadata.get("voiceContractValidation") or {}
            if options.get("voiceClips"):
                from .audio_first import attach_audio_master, saved_voice_master

                update(message="제출에 사용한 화자 합성 음원을 영상에 입힙니다.")
                master = await asyncio.to_thread(saved_voice_master, reference.parent, metadata.get("voiceMaster"))
                await attach_audio_master(candidate, master, candidate)
                audio_delivery = {
                    "status": "voice_master_attached",
                    "voiceEnabled": True,
                    "musicEnabled": metadata["voiceMaster"]["hasMusic"],
                    "finalAudioTrack": True,
                    "referenceAudioReused": True,
                    "wanAudioControl": "voice_master",
                    "voiceContent": "not_assessed",
                    "lipSync": "not_assessed",
                }
            else:
                if options.get("audioMode") == "bgm":
                    update(message="첨부 음원을 영상에 합성합니다.")
                audio_delivery = await finish_video_audio(
                    candidate, self.assets, options,
                    voice_expected=bool(voice.get("utterances") or voice.get("performances")),
                    dialogue_windows=(metadata.get("deliveryDirection") or {}).get("dialogueAudioWindows"),
                    job_id=job_id,
                    wan_control=metadata.get("wanAudioControl") if client.capabilities.provider == "wan" else None,
                )
            if audio_delivery:
                update(metadata={**metadata, "audioDelivery": audio_delivery})
            await finish_output_aspect(self, job, candidate, update)
            await self._review_completed_video(job, owner, reference, candidate, folder, update)
            if not self.store.publish_result(job_id, owner, candidate, VideoJobPaths(self.root, job_id).result):
                raise LostLease()
            logging.getLogger("uvicorn.error").info("[작업 %s] 영상 생성 완료", job_id)
            self.result_asset(self.store.get(job_id))
            await asyncio.to_thread(finalize_video_usage, self, job_id)
            return
        if state in ("FAILED", "CANCELED", "UNKNOWN"):
            metadata = {**self.store.get(job_id)["metadata"]}
            if failure := result.get('provider_failure'):
                failure = dict(failure)
                delivery = metadata.get('referenceDelivery') or {}
                images = delivery.get('imageAssets') or []
                # The vendor's content index is not an index into reference_images.
                if failure.get('kind') == 'reference_image_privacy' and delivery.get('imageCount') == len(images) == 1:
                    failure['imageAsset'] = images[0]
                metadata['providerFailure'] = failure
                result = {**result, 'provider_failure': failure}
            message = client.failure_message(result)
            metadata['providerError'] = message
            if state == "FAILED":
                update(metadata=metadata)
                raise VideoGenerationRejected(message)
            update(state="failed", message=message, metadata=metadata, lease=0)
            await asyncio.to_thread(finalize_video_usage, self, job_id)
            return
        if state not in ("PENDING", "RUNNING") or time.monotonic() > deadline:
            raise VideoError(
                "영상 작업 상태를 확정하지 못했습니다. 작업을 재생성하지 않고 기존 ID로 상태 조회를 이어갑니다."
            )
        await asyncio.sleep(15)
