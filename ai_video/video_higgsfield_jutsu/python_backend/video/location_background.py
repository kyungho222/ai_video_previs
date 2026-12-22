"""Prepare a shared environment reference for each continuous location in WAN event delivery."""

import asyncio
import hashlib
import json
import logging

import httpx
from PIL import Image

from ..integrations.openai_accounts import openai_accounts
from ..assets.asset_roles import canonical_asset_role
from ..spatial.spatial_guide_frames import sample_frames
from ..spatial.spatial_guide_generation import OpenAIGuideImageEditor
from ..spatial.spatial_guides import image_data_url
from .errors import GuideError


def location_spans(scenes):
    spans = []
    for scene in scenes:
        if not spans or (scene.get('continuity') or {}).get('mode') == 'location_change':
            spans.append([])
        spans[-1].append(scene)
    return spans


async def prepare_location_backgrounds(service, reference, directory, contract, assets, *,
                                       output_duration, image_capacity, presentation, check_owner):
    scenes = ((contract or {}).get('execution') or {}).get('scenes', [])
    registered = [asset for asset in assets if canonical_asset_role(asset.get('role')) == 'background']
    partial_backgrounds = [asset for asset in registered if asset.get('backgroundCoverage') == 'partial']
    if (not scenes or registered and not partial_backgrounds
            or not partial_backgrounds and (len(scenes) == 1 or reference is None)
            or image_capacity + len(partial_backgrounds) < 1):
        return []
    key = await openai_accounts.resolve_openai_key(service.config.get('OPENAI_API_KEY'))
    if not key:
        return []
    source_duration = contract['duration']
    scale = output_duration / source_duration
    model = service.config.get('SPATIAL_GUIDE_IMAGE_MODEL', 'gpt-image-2')
    edit = OpenAIGuideImageEditor(key, model=model, transport=service.transport, presentation_rules=presentation)
    directory.mkdir(parents=True, exist_ok=True)
    backgrounds = []
    replaced_count = 0
    for index, span in enumerate(location_spans(scenes)):
        # Registered partial views describe the opening location.
        partials = partial_backgrounds if index == 0 else []
        if reference is None and not partials:
            continue
        if len(backgrounds) >= image_capacity + replaced_count + len(partials):
            break
        start, end = span[0]['start'], span[-1]['end']
        destination = directory / str(index)
        destination.mkdir(exist_ok=True)
        # Prefer wide views when provided. Use at most two camera viewpoints to
        # constrain fixed geography without making either view the output framing.
        views = sorted(span, key=lambda scene: (
            (scene.get('camera') or {}).get('framing') not in ('wide', 'full'), scene['start']))[:2]
        fractions = [((scene['start'] + scene['end']) / 2) / source_duration for scene in views]
        if check_owner:
            check_owner()
        try:
            frames = (await asyncio.to_thread(sample_frames, reference, destination, len(views), 'references',
                                              frame_fractions=fractions) if reference is not None else [])
            paths = [frame['path'] for frame in frames]
            opening_hint = ''
            if partials:
                paths = [asset['path'] for asset in partials] + paths
                opening_hint = (
                    f'The first {len(partials)} image(s) show partial views of this same place. '
                    'Treat their visible architecture, landmarks, materials and furniture arrangement as authoritative. '
                    'Extend that environment past the image edges into a wider view. Keep the depicted fixtures and '
                    'furniture in place, and use the wider viewpoint to reveal only additional connected areas. Preserve natural '
                    'perspective and scale. '
                )
            prompt = (
                'Create one wide establishing image of the shared physical location for these shots. '
                'Reveal the surrounding walkable area and retain the relative positions of fixed landmarks, '
                'entrances, boundaries and large structures across camera viewpoints. '
                'Use only the static environment. Keep the room empty of people, mannequins, silhouettes, '
                'floor markers and separate foreground action props. No labels, split screens or diagrams. ' + opening_hint +
                'Use these shot descriptions only to identify the environment and its static features: ' +
                json.dumps([scene.get('description', '') for scene in span], ensure_ascii=False)
            )
            images = [{'image_url': image_data_url(path)} for path in paths]
            body = {'images': images, 'prompt': prompt, 'size': '1536x1024', 'quality': 'medium',
                    'output_format': 'png', 'n': 1, 'background': 'opaque'}
            digest = hashlib.sha256(json.dumps([model, presentation, body], sort_keys=True).encode()).hexdigest()
            target = destination / f'{digest}.png'
            if not target.is_file():
                content = await edit(body)
                if check_owner:
                    check_owner()
                temporary = target.with_suffix('.part')
                temporary.write_bytes(content)
                temporary.replace(target)
            with Image.open(target) as picture:
                picture.verify()
        except (GuideError, httpx.HTTPError, OSError, ValueError) as error:
            logging.getLogger('uvicorn.error').warning(
                '[video-background] 장소 배경 참조 생성 실패 · 장소 %s · %s', index + 1, type(error).__name__)
            continue
        source_ids = [asset['id'] for asset in partials]
        replaced_count += len(source_ids)
        backgrounds.append({
            'sourceBackgroundAssetIds': source_ids,
            'id': 'location-background-' + digest, 'path': target, 'name': target.name, 'role': 'background',
            'mediaType': 'image/png', 'label': f'Wide location reference {index + 1}',
            'locationWindow': [round(start * scale, 6), round(end * scale, 6)],
        })
    return backgrounds

