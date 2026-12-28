"""Video task execution, lease heartbeat, cancellation and provider-job resume."""
import asyncio
import contextlib
import time
from ..service.pipeline_log import log_message, logger
from .errors import VideoError, PromptLengthError, VideoGenerationRejected
from .models import effective_video_options, wan_fallback_resolution
from ..audio.character_voice import VoiceContractError
from . import results as video_results
from .results import LostLease
from ..storage.video_paths import VideoJobPaths
from .segments import run_segments
from ..usage.stage_usage import STAGE_USAGE_SINK as VIDEO_USAGE_SINK
from ..integrations.openai_accounts import ACCOUNT_DB_FIELD, openai_accounts

def retry_failed_generation(job, error, update):
    metadata = job["metadata"]
    task_id = job["provider_id"]
    if (not task_id or metadata.get("videoGenerationRetry") or metadata.get("videoModelFallback")
            or (metadata.get("providerFailure") or {}).get("retryable") is False):
        return False

    options = effective_video_options(job)
    retry = {"provider": options["provider"], "model": options["model"],
             "failedTaskId": task_id, "error": str(error)}
    metadata = {key: value for key, value in metadata.items()
                if key not in ("providerError", "providerFailure", "referenceDelivery")}
    update(state="queued", provider_id=None, metadata={**metadata, "videoGenerationRetry": retry},
           message="공급사가 생성 실패를 확인했습니다. 같은 모델로 한 번 다시 생성합니다.")
    logger.info("[video-model] job=%s · 동일 모델 재시도 1/1 · 모델=%s · 이전 작업=%s · 사유=%s",
                job["id"], options["model"], task_id, log_message(str(error)))
    return True


def wan_fallback(self, job, error, update):
    options = effective_video_options(job)
    wan = self.adapters.get("wan")
    failure = job["metadata"].get("providerFailure") or {}
    if (options.get("provider", "wan") == "wan" or not wan or not wan.configured
            or failure.get("kind") == "content_policy_violation"):
        return False

    selected = self.adapter_for(options)
    if selected.capabilities.strict_selection:
        return False
    capabilities = wan.capabilities
    region = options["region"]
    if region not in capabilities.regions:
        preferred = self.service.config.get("VIDEO_REGION") or self.service.config.get("WAN_REGION")
        region = preferred if preferred in capabilities.regions else capabilities.regions[0]
    resolution = wan_fallback_resolution(options["resolution"])
    metadata = job["metadata"]
    reason = "generation_failed" if job["provider_id"] else "submission_rejected"
    compression = metadata.get("hailuoPromptCompression")
    if compression and compression["afterCharacters"] > compression["limit"]:
        reason = "prompt_limit_exceeded"
    fallback = {
        "reason": reason,
        "previousProvider": options["provider"],
        "previousModel": options["model"],
        "previousTaskId": job["provider_id"],
        "error": str(error),
        "options": {"provider": capabilities.provider, "model": capabilities.model,
                    "region": region, "resolution": resolution},
    }
    for key in ("providerFailure", "hailuoPromptCompression"):
        if key in metadata:
            fallback[key] = metadata[key]
    # Keep intake data and receipts. Rebuild the prompt and media under WAN's rules.
    metadata = {key: metadata[key] for key in (
        "ai_usage", "requestDefaults", "videoModelSelection", "promptFilter", "sourceIdentity",
        "videoGenerationRetry",
    ) if key in metadata}
    update(state="queued", provider_id=None, metadata={**metadata, "videoModelFallback": fallback},
           message="선택한 모델에서 영상 생성에 실패했습니다. WAN으로 이어서 생성합니다.")
    logger.info("[video-model] job=%s · WAN 전환 · 이전=%s/%s · 사유=%s",
                job["id"], fallback["previousProvider"], fallback["previousModel"], fallback["reason"])
    return True


async def run(self, job_id, owner):
    def update(**values):
        if 'metadata' in values:
            existing = self.store.get(job_id)['metadata'].get('ai_usage', [])
            incoming = values['metadata'].get('ai_usage', [])
            receipts = {row['id']: row for row in [*existing, *incoming] if row.get('id')}
            values['metadata'] = {**values['metadata'], 'ai_usage': list(receipts.values())}
        if not self.store.update(job_id, owner=owner, **values):
            raise LostLease()
        state = values.get("state")
        if values.get("message") and state in ("preparing", "running", "downloading"):
            logger.info("[작업 %s] 영상 진행 · %s", job_id, log_message(values["message"]))
        elif state == "failed":
            logger.error("[작업 %s] 영상 생성 실패 · %s", job_id,
                         log_message(values.get("message") or "상세 오류 없음"))

    async def heartbeat():
        while True:
            if not self.store.heartbeat(job_id, owner=owner):
                return
            await asyncio.sleep(15)

    pulse = asyncio.create_task(heartbeat())
    job = self.store.get(job_id)
    options = job["options"]
    paths = VideoJobPaths(self.root, job_id)
    folder = paths.folder
    temporary_files = set()

    def capture_analysis_usage(row):
        current = self.store.get(job_id)
        metadata = current['metadata']
        rows = [item for item in metadata.get('ai_usage', []) if item.get('id') != row.get('id')]
        update(metadata={**metadata, 'ai_usage': [*rows, row]})

    usage_token = VIDEO_USAGE_SINK.set(capture_analysis_usage)
    terminal_usage_recorded = False
    try:
        folder.mkdir(parents=True, exist_ok=True)
        logger.info("[작업 %s] 영상 실행 슬롯 대기", job_id)
        async with self.service.slots, openai_accounts.scope(options.get(ACCOUNT_DB_FIELD)):
            while True:
                job = self.store.get(job_id)
                job = {**job, "options": effective_video_options(job)}
                work = paths.work(job["options"])
                work.mkdir(parents=True, exist_ok=True)
                reference = work / (owner + "-previs.mp4")
                candidate = work / (owner + "-result.mp4")
                temporary_files.update((reference, candidate))
                try:
                    if not job["provider_id"] and not job["metadata"].get("segmentedDelivery"):
                        job = await self._prepare_submission(job, owner, reference, folder, update)
                        job = {**job, "options": effective_video_options(job)}
                    else:
                        logger.info("[작업 %s] 기존 영상 작업의 상태 조회 재개", job_id)
                    if job["metadata"].get("segmentedDelivery"):
                        await run_segments(self, job, owner, reference, candidate, folder, update)
                    else:
                        await self._wait_for_result(job, owner, reference, candidate, folder, update)
                        terminal_usage_recorded = True
                    break
                except VideoGenerationRejected as error:
                    current = self.store.get(job_id)
                    if (not current["metadata"].get("segmentedDelivery")
                            and retry_failed_generation(current, error, update)):
                        continue
                    if not wan_fallback(self, current, error, update):
                        update(state="failed", message=str(error), lease=0)
                        break
    except asyncio.CancelledError:
        logger.warning("[작업 %s] 영상 처리 중단 · 서버 종료", job_id)
        self.store.update(job_id, owner=owner, lease=0)
        raise
    except LostLease:
        logger.warning("[작업 %s] 영상 실행 권한 만료 · 처리 중단", job_id)
        return
    except Exception as error:
        current = self.store.get(job_id)
        if isinstance(error, VoiceContractError):
            labels = {
                'speaker_unresolved': '발화자 미연결',
                'source_dialogue_unresolved': '대사·가사에서 발화 원문을 추출하지 못함',
                'vocal_speaker_unresolved': '발화자 미연결',
                'vocal_voice_binding_unresolved': '음성 참조 미연결',
                'invalid_voice_binding': '음성 참조 불일치',
                'vocal_timing_unresolved': '발화 시간 미확정',
                'invalid_vocal_window': '발화 시간 범위 오류',
                'legacy_unconfirmed_voice_event': '원문에 없는 발화',
                'duplicate_vocal_metadata_conflict': '중복 발화 정보 충돌',
                'speaker_language_conflict': '발화 언어 충돌',
            }
            kinds = list(dict.fromkeys(
                row.get('kind', 'unknown') for row in error.issues if isinstance(row, dict)))
            summary = ' · '.join(dict.fromkeys(labels.get(kind, '기타 계약 불일치') for kind in kinds))
            message = ('음성 발화 검증 미충족 · ' + (summary or '계약 정보 확인 필요') +
                       ' · 상세: voiceContractValidation.issues')
            validation = current.get('metadata', {}).get('voiceContractValidation', {})
            metadata = {**current.get('metadata', {}), 'voiceContractValidation': {
                **validation, 'status': 'blocked', 'issues': error.issues,
                'scenePreserved': True}}
            self.store.update(job_id, owner=owner, metadata=metadata)
        else:
            message = (
                str(error)
                if isinstance(error, (VideoError, PromptLengthError))
                else "영상 처리 중 오류가 발생했습니다. 저장된 작업 상태를 확인하세요."
            )
        if current["provider_id"]:
            logger.warning("[작업 %s] 영상 처리 오류 · 상태 조회 재개 예정 · %s · %s",
                           job_id, type(error).__name__, log_message(message))
            self.store.update(
                job_id, owner=owner, state="running", message=message, lease=time.time() + 30
            )
        else:
            logger.error("[작업 %s] 영상 생성 실패 · %s · %s",
                         job_id, type(error).__name__, log_message(message))
            self.store.update(job_id, owner=owner, state="failed", message=message, lease=0)
    finally:
        VIDEO_USAGE_SINK.reset(usage_token)
        if not terminal_usage_recorded:
            await asyncio.to_thread(video_results.finalize_video_usage, self, job_id)
        pulse.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await pulse
        for path in temporary_files:
            path.unlink(missing_ok=True)
