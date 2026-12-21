"""Register an asset's metering and completion through the shared database outbox."""
import json
import logging
import sqlite3
from datetime import datetime

from ai_video.video_higgsfield_jutsu.python_backend.usage.ai_usage import SUCCESS
from ai_video.video_higgsfield_jutsu.python_backend.usage.usage_database import resolve_member_id

JOB_TYPE = "design_asset"
DEFAULT_DB_NAME = "aniestkh"
DEFAULT_CHATBOT_ID = "6a905a5e-e697-43da-b4ab-67484c292eb9"
logger = logging.getLogger("uvicorn.error")


def register_generation(
    outbox, *, requested: bool, work: dict, job_id: str, usage: dict, saved: dict | None,
    description_usage: dict | None = None,
):
    if not requested:
        return "disabled"
    if outbox is None:
        return "writes_disabled"
    if usage.get("call_status") not in SUCCESS:
        return "call_failed"

    context = {
        **work,
        "job_id": job_id,
        "request_id": job_id,
        "job_type": JOB_TYPE,
        "usageLogEnabled": True,
        "usageLogOverride": True,
    }
    try:
        context["usageMemberId"] = resolve_member_id(context, outbox.config)
        if saved is not None:
            context["imageCreation"] = {
                "chatbot_id": work["chatbotid"],
                "prompt": saved["prompt"],
                "log_type": (saved.get("style") or {}).get("id", "photo"),
                "count": 1,
                "ratio": saved["metadata"]["aspectRatio"],
                "model": saved["model"],
                "device": "p",
                "token": usage.get("total_tokens"),
                "image_title": saved.get("description"),
                "created_at": datetime.fromisoformat(saved["createdAt"]).strftime("%Y-%m-%d %H:%M:%S"),
                "create_images": json.dumps([saved["publicUrl"]]) if saved.get("publicUrl") else "",
                "type": "image",
                "session_id": None,
            }
        outbox.submit(usage, context)
        deliveries = [usage["id"]]
        if description_usage is not None and description_usage.get("call_status") in SUCCESS:
            outbox.submit(description_usage, {key: value for key, value in context.items() if key != "imageCreation"})
            deliveries.append(description_usage["id"])
        if all(outbox.has_delivery(id_) for id_ in deliveries):
            return "queued"
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
        logger.warning("[에셋 기록] 등록 준비 실패 · job=%s · %s", job_id, type(error).__name__)
    return "queue_error"
