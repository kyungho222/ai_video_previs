"""Decide whether a failed video request can retry or switch providers."""
from ..service.pipeline_log import log_message, logger
from .models import effective_video_options, wan_fallback_resolution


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
