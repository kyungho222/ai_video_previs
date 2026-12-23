"""Persist voice generation receipts through the existing usage table outbox."""
from datetime import datetime, timezone
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field


DEFAULT_DB = "dev_user"
DEFAULT_CHATBOT = UUID("651ac4ef-9f0f-44d4-9f54-1062bd0194ea")
DEFAULT_MEMBER = "kyunghol"


class VoiceUsageSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    db_name: str = Field(DEFAULT_DB, pattern=r"^[A-Za-z0-9_]{1,64}$")
    chatbotid: UUID = DEFAULT_CHATBOT
    mb_id: str = Field(DEFAULT_MEMBER, min_length=1, max_length=50)
    usageLogEnabled: bool = True


def queue_voice_usage(outbox, settings, job_id, stage, provider, model, calls, samples):
    if not settings.usageLogEnabled:
        return "disabled"
    if outbox is None:
        return "writes_disabled"
    if not calls:
        return "not_metered"

    context = {
        **settings.model_dump(mode="json"),
        "usageLogOverride": True,
        "job_type": "voice_asset",
        "job_id": str(job_id),
    }
    offset = 0
    queued = []
    for index, call in enumerate(calls):
        batch = samples[offset:offset + call.candidate_count]
        offset += call.candidate_count
        duration = call.duration
        duration_source = "provider"
        if duration is None and batch:
            duration = round(sum(sample["duration"] for sample in batch), 3)
            duration_source = "saved_audio_samples"
        partial = ["input_tokens", "output_tokens", "cached_tokens", "total_tokens", "cost_usd"]
        for key, value in (("credits_charged", call.credits), ("provider_request_id", call.request_id),
                           ("duration_seconds", duration)):
            if value is None:
                partial.append(key)
        ident = str(uuid5(job_id, f"voice-usage:{index}"))
        outbox.submit({
            "id": ident, "provider": provider, "model": model, "modality": "audio",
            "billing_unit": "character" if call.quantity is not None else "generation",
            "quantity": call.quantity if call.quantity is not None else call.candidate_count,
            "duration_seconds": round(duration, 3) if duration is not None else None,
            "credits_charged": call.credits, "latency_ms": call.latency_ms,
            "provider_request_id": call.request_id, "call_status": "completed",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "raw_usage": {"call_stage": stage, "partial_fields": partial,
                          **({"duration_source": duration_source} if duration is not None else {})},
        }, {**context, "request_id": ident, "output_files": [sample["id"] for sample in batch]})
        queued.append(outbox.has_delivery(ident))
    return "queued" if all(queued) else "queue_error"
