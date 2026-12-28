"""Video model capabilities and adapter registration."""

from dataclasses import dataclass
from typing import Callable, Protocol
from .errors import VideoError


VIDEO_PROMPT_TARGET = 15000
DEFAULT_VIDEO_PROMPT_LIMIT = 20000


def video_prompt_target(prompt_limit, target=None):
    return min(VIDEO_PROMPT_TARGET if target is None else target, prompt_limit)


@dataclass(frozen=True)
class VideoCapabilities:
    provider: str
    label: str
    model: str
    regions: tuple[str, ...]
    resolutions: tuple[str, ...] = ("480P", "720P", "1080P")
    reference_modes: tuple[str, ...] = ("images", "video", "spatial", "spatial_motion")
    spatial_inputs: tuple[str, ...] = ("references", "first_frame", "first_last")
    reference_image_limit: int = 10
    prompt_limit: int = DEFAULT_VIDEO_PROMPT_LIMIT
    image_min_side: int = 240
    image_max_side: int = 8000
    image_max_aspect: float = 8
    prompt_extend: bool = False
    reference_audio_limit: int = 0
    voice_id_support: bool = False
    audio_reference_control: str = "none"
    catalog_aliases: tuple[tuple[str, str], ...] = ()
    min_duration: int = 1
    max_duration: int | None = None
    max_sequence_duration: int | None = None
    prompt_target: int | None = None
    prompt_profile: str = ""
    use_wan_direction: bool = False
    require_concrete_ratio: bool = False
    duration_choices: tuple[int, ...] = ()
    duration_by_resolution: tuple[tuple[str, tuple[int, ...]], ...] = ()
    duration_by_reference: tuple[tuple[str, tuple[int, ...]], ...] = ()
    strict_selection: bool = False
    native_audio_switch: bool = False
    asset_only_min: int = 0
    default_reference_mode: str | None = None
    reference_note: str = ""
    max_landscape_aspect: str = "16:9"

    def allowed_durations(self, resolution=None, mode=None, spatial_input=None):
        choices = self.duration_choices
        by_resolution = dict(self.duration_by_resolution).get(resolution, choices)
        reference = spatial_input if mode in ("spatial", "spatial_motion") else mode
        by_reference = dict(self.duration_by_reference).get(reference, choices)
        return tuple(value for value in choices if value in by_resolution and value in by_reference)

    @property
    def request_max_duration(self):
        return self.max_sequence_duration or self.max_duration

    @property
    def assembly_prompt_limit(self):
        if self.prompt_profile == "hailuo-03":
            return DEFAULT_VIDEO_PROMPT_LIMIT
        return self.prompt_limit

    @property
    def direction_provider(self):
        return "wan" if self.use_wan_direction else self.provider

    @property
    def image_constraints(self):
        return {
            "min_side": self.image_min_side,
            "max_side": self.image_max_side,
            "max_aspect": self.image_max_aspect,
        }


class VideoAdapter(Protocol):
    """Adapters return a task ID from submit and normalized status from poll.

    poll returns task_status (SUCCEEDED/FAILED/CANCELED/UNKNOWN or a pending state),
    plus video_url on success. Upload and download hide provider storage details.
    """

    capabilities: VideoCapabilities
    configured: bool

    async def upload(self, path, region, *, media_type="video/mp4"): ...
    async def submit(self, reference, prompt, duration, resolution, region, **kwargs): ...
    async def poll(self, task_id, region): ...
    async def download(self, url, target, **kwargs): ...
    def build_media(self, mode, spatial_input, assets, guides, motion_url): ...
    def failure_message(self, result): ...


_FACTORIES: dict[str, Callable] = {}


def register_video_adapter(provider, factory):
    if not provider or not callable(factory):
        raise ValueError("A provider identifier and adapter factory are required")
    _FACTORIES[provider] = factory


def register_builtin_adapters():
    if "wan" not in _FACTORIES:
        from .adapters.wan import WanClient

        register_video_adapter(
            "wan",
            lambda config, transport: WanClient(
                config.get("DASHSCOPE_API_KEY") or config.get("ALIBABA_API_KEY"),
                transport=transport,
            ),
        )


    if "replicate_video" not in _FACTORIES:
        from .adapters.replicate import SeedanceAdapter

        register_video_adapter(
            "replicate_video",
            lambda config, transport: SeedanceAdapter(
                config.get("REPLICATE_API_TOKEN"), transport=transport,
            ),
        )

    if "meta_video" not in _FACTORIES:
        from .adapters.muse import MuseVideoAdapter

        register_video_adapter(
            "meta_video",
            lambda config, transport: MuseVideoAdapter(
                config.get("META_MODEL_API_KEY") or config.get("MODEL_API_KEY"),
                transport=transport,
            ),
        )


    if "runway_video" not in _FACTORIES:
        from .adapters.runway import RunwayGen45Adapter

        register_video_adapter(
            "runway_video",
            lambda config, transport: RunwayGen45Adapter(
                config.get("RUNWAYML_API_KEY") or config.get("RUNWAYML_API_SECRET"), transport=transport,
            ),
        )


def video_adapters(config, transport=None):
    register_builtin_adapters()
    return {name: factory(config, transport) for name, factory in _FACTORIES.items()}


def video_model_adapters(adapters):
    from .adapters.replicate import SEEDANCE_26_MODEL, SEEDANCE_VARIANTS, HailuoAdapter, HappyWanAdapter, SeedanceAdapter
    from .adapters.replicate_models import Kling45PreviewAdapter, PixVerseV7Adapter, Seedance26Adapter
    from .adapters.catalog_models import (
        GrokImagine15Adapter, Hailuo02Adapter, Kling30Adapter, Kling40Adapter, Veo31Adapter,
    )

    models = {(provider, adapter.capabilities.model): adapter for provider, adapter in adapters.items()}
    seedance = adapters.get("replicate_video")
    if isinstance(seedance, SeedanceAdapter):
        for factory in (HailuoAdapter, HappyWanAdapter, Seedance26Adapter, Kling45PreviewAdapter,
                        PixVerseV7Adapter, Kling40Adapter, Kling30Adapter, Hailuo02Adapter,
                        Veo31Adapter, GrokImagine15Adapter):
            model_adapter = factory(seedance.token, transport=seedance.transport)
            models["replicate_video", model_adapter.capabilities.model] = model_adapter
        for model in SEEDANCE_VARIANTS:
            if model not in (seedance.capabilities.model, SEEDANCE_26_MODEL):
                models["replicate_video", model] = SeedanceAdapter(
                    seedance.token, transport=seedance.transport, model=model
                )
    return models


def supports_video_output(capabilities, *, duration=None, resolution=None):
    return ((resolution is None or resolution in capabilities.resolutions)
            and (duration is None or (duration >= capabilities.min_duration
                 and (capabilities.request_max_duration is None or duration <= capabilities.request_max_duration))))


def default_video_adapter(adapters, model_adapters, *, provider=None, duration=None, resolution=None):
    from .adapters.replicate import HAPPYWAN_MODEL

    wan = adapters.get("wan")
    if provider is not None and provider not in adapters:
        raise ValueError("VIDEO_DEFAULT_PROVIDER must name a registered video adapter")
    happywan = model_adapters.get(("replicate_video", HAPPYWAN_MODEL))
    if provider is None:
        preferred = happywan or wan or next(iter(adapters.values()))
    else:
        preferred = (happywan if provider == "replicate_video" else None) or adapters[provider]
    if (wan is not None and wan.configured and
            (not preferred.configured or not supports_video_output(
                preferred.capabilities, duration=duration, resolution=resolution)) and
            supports_video_output(wan.capabilities, duration=duration,
                                  resolution=wan_fallback_resolution(resolution))):
        return wan
    return preferred


def resolve_video_model(model_adapters, default_adapter, provider, model):
    """Resolve a public model ID to a configured execution adapter."""
    requested_provider = provider if isinstance(provider, str) and 0 < len(provider) <= 64 else None
    requested_model = model if isinstance(model, str) and 0 < len(model) <= 128 else None
    if model is None or model == "":
        reason = "model_missing"
    elif requested_model is None or (provider is not None and requested_provider is None):
        reason = "model_invalid"
    else:
        matches = [
            adapter for key, adapter in model_adapters.items()
            if any(
                name == requested_model and (provider is None or vendor == requested_provider)
                for vendor, name in (key, *adapter.capabilities.catalog_aliases)
            )
        ]
        if len(matches) == 1 and (matches[0].configured or matches[0].capabilities.strict_selection):
            return matches[0], {
                "requestedProvider": requested_provider, "requestedModel": requested_model,
                "fallbackReason": None,
            }
        reason = "adapter_unconfigured" if len(matches) == 1 else "model_unavailable"
    return default_adapter, {
        "requestedProvider": requested_provider, "requestedModel": requested_model,
        "fallbackReason": reason,
    }


def wan_fallback_resolution(resolution):
    return {"768P": "720P", "2K": "1080P"}.get(resolution, resolution)


def effective_video_options(job):
    fallback = job["metadata"].get("videoModelFallback") or {}
    return {**job["options"], **fallback.get("options", {})}


def registered_video_models(model_adapters):
    from ..integrations.whoami import get_video_catalog

    connected = set(model_adapters)
    for adapter in model_adapters.values():
        connected.update(adapter.capabilities.catalog_aliases)
    return [
        {**row, "status": "adapter_pending"}
        for row in get_video_catalog()
        if (row["provider"], row["model"]) not in connected
    ]


def validate_video_input(adapter, mode, spatial_input, duration, resolution, region, image_count, *, sequence=False):
    capabilities = adapter.capabilities
    if mode not in capabilities.reference_modes:
        raise VideoError("선택한 영상모델이 해당 참조 입력 방식을 지원하지 않습니다.")
    if mode in ("spatial", "spatial_motion") and spatial_input not in capabilities.spatial_inputs:
        raise VideoError("선택한 영상모델이 해당 공간 이미지 입력을 지원하지 않습니다.")
    if resolution not in capabilities.resolutions or region not in capabilities.regions:
        raise VideoError("선택한 영상모델의 해상도·리전 설정을 확인하세요.")
    if type(duration) is not int or duration < capabilities.min_duration:
        raise VideoError(f"선택한 영상모델의 영상 길이는 {capabilities.min_duration}초 이상이어야 합니다.")
    limit = capabilities.request_max_duration if sequence else capabilities.max_duration
    if limit is not None and duration > limit:
        raise VideoError(f"선택한 영상모델의 영상 길이는 최대 {limit}초입니다.")
    if capabilities.duration_choices:
        allowed = capabilities.allowed_durations(resolution, mode, spatial_input)
        if duration not in allowed:
            choices = ", ".join(f"{value}초" for value in allowed)
            raise VideoError(f"{capabilities.label}의 선택한 해상도·참조 방식에서 가능한 길이: {choices}.")
    if mode == "images" and image_count < capabilities.asset_only_min:
        raise VideoError(f"{capabilities.label}에는 참조 이미지가 최소 {capabilities.asset_only_min}장 필요합니다.")
    if image_count > capabilities.reference_image_limit:
        raise VideoError(
            f"선택한 영상모델의 참조 이미지 한도는 {capabilities.reference_image_limit}장입니다."
        )
