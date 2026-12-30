"""Project-wide production defaults shared by storyboard, previs and video."""

from collections import Counter
import hashlib
import json
from pathlib import Path
import re

from fastapi import HTTPException

from .assets.asset_object_bindings import bilingual_person_names, character_gender, registered_character_gender
from .movie_jobs import CLIP_HEADER, PROJECT_JOB_HEADER
from .scenario.sections import mask_dialogue
from .storage.repositories import runtime_base


def movie_scene_key(clip):
    scenario_id, index = clip.get("scenarioJobId"), clip.get("sceneIndex")
    if type(index) is not int:
        frame = clip.get("storyboardFrame")
        index = frame.get("index") if isinstance(frame, dict) else None
    if type(index) is not int:
        return (clip.get("id") if isinstance(clip.get("id"), str) else None,)
    if isinstance(scenario_id, str) and scenario_id:
        return scenario_id, index
    return index, *(clip[key] if isinstance(clip.get(key), str) else "" for key in ("title", "prompt", "direction"))


def adopted_clip_attempt(clip):
    chosen = clip.get("selected")
    attempts = clip.get("attempts")
    if not chosen or not isinstance(attempts, list):
        return None
    return next((row for row in attempts if isinstance(row, dict)
                 and row.get("videoId") == chosen and row.get("state") == "completed"
                 and row.get("planVersion") == clip.get("planVersion")), None)


def current_scenario_clips(document):
    scenario_id = document.get("scenarioJobId")
    version = document.get("scenarioPlanVersion")
    return [clip for clip in document["clips"]
            if (not scenario_id or not clip.get("scenarioJobId") or clip["scenarioJobId"] == scenario_id)
            and (version is None or clip.get("productionPlanVersion") in (None, version))]


def movie_timeline_clips(clips):
    selected = {}
    for clip in clips:
        key = movie_scene_key(clip)
        current = selected.setdefault(key, None)
        if clip.get("excludedFromEdit") is True:
            continue
        if current is None or (adopted_clip_attempt(current) is None and adopted_clip_attempt(clip) is not None):
            selected[key] = clip
    return [clip for clip in selected.values() if clip is not None]


def production_cast(document):
    if document.get("planStatus") != "confirmed":
        return []
    actors = (document.get("plan") or {}).get("characters", ())
    assets = {asset["id"]: asset for asset in document["assets"] if asset.get("role") == "character"}
    labels = {asset["id"]: asset.get("label", "") for asset in document["assets"]}
    reserved = {actor["assetId"] for actor in actors if actor.get("assetId")}
    candidates = {}
    for actor in actors:
        gender = character_gender(actor["role"])
        if actor.get("assetId") or not gender:
            continue
        matches = [ident for ident, asset in assets.items() if ident not in reserved
                   and (asset.get("gender") or registered_character_gender(asset)) == gender]
        if len(matches) == 1:
            candidates[actor["id"]] = matches[0]
    counts = Counter(candidates.values())
    result = []
    for actor in actors:
        appearance = actor["appearance"].strip()
        wardrobe = actor.get("wardrobe", "").strip()
        if not wardrobe:
            # Legacy plans combine appearance and expression. Retain just an authored wearing clause.
            wardrobe = next((clause.strip() for clause in re.split(r"[,，.;。]", appearance)
                             if re.search(r"(?:을|를)\s*(?:입|걸치|착용|신|쓰)|\s차림(?:$|[이가은는]|을)|\bwear(?:s|ing)?\b", clause, re.I)), "")
        if not wardrobe:
            wardrobe = ", ".join(labels[ident] for ident in actor.get("wardrobeAssetIds", ()) if labels.get(ident))
        candidate = candidates.get(actor["id"])
        result.append({"id": actor["id"], "name": actor["name"], "role": actor["role"],
                       "appearance": appearance, "wardrobe": wardrobe,
                       "assetId": actor.get("assetId") or (candidate if counts[candidate] == 1 else None),
                       **{key: actor[key] for key in ("voiceAssetId", "wardrobeAssetIds") if actor.get(key)}})
    return result


def project_look(document):
    plan = (document.get("plan") or {}) if document.get("planStatus") == "confirmed" else {}
    locations = plan.get("locations", ())
    setting = locations[0] if len(locations) == 1 else {}
    return {"visualStyle": plan.get("visualStyle", ""), "cast": production_cast(document),
            "setting": " · ".join(setting[key] for key in ("name", "features", "timeOfDay") if setting.get(key)),
            **({"locations": locations} if locations else {})}


def look_digest(look):
    return hashlib.sha256(json.dumps(look, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

def movie_scenario_context(request, service):
    project_id = request.headers.get(PROJECT_JOB_HEADER)
    if not project_id:
        return None
    from .movie import MovieProjects, movie_dialogue_source, validate_uuid

    document = MovieProjects(runtime_base(service.root) / "runtime" / "movie").get(validate_uuid(project_id))["document"]
    if document.get("planStatus") != "confirmed":
        if document.get("plan") is not None:
            raise HTTPException(409, "캐릭터와 의상 연결을 확인하고 기획을 확정하세요.")
        return None
    plan = document["plan"]
    cast = production_cast(document)
    dialogue_source = document.get("scenarioDialogueSource", movie_dialogue_source(document))
    requirements = document.get("scenarioRequirements", "").strip()
    return {
        "planVersion": document.get("planVersion", 0),
        "characterCount": len(cast),
        "cast": cast,
        "assets": [{key: asset[key] for key in ("id", "label", "role")} for asset in document["assets"]],
        "props": plan["props"],
        "locations": plan["locations"],
        "storyBeats": plan["storyBeats"],
        "dialogueSource": "\n\n".join(part for part in (dialogue_source, requirements) if part),
    }


def movie_clip_context(request, runtime_root, *, previs=False, planned_start=False):
    project_id = request.headers.get(PROJECT_JOB_HEADER)
    clip_id = request.headers.get(CLIP_HEADER)
    if not project_id or not clip_id:
        return None
    from .movie import MovieProjects, validate_uuid
    project = MovieProjects(Path(runtime_root) / "runtime" / "movie").get(validate_uuid(project_id))
    document = project["document"]
    clip = next((row for row in document["clips"] if row.get("id") == clip_id), None)
    if clip is None:
        raise HTTPException(404, "영화 프로젝트에서 제작 클립을 찾을 수 없습니다.")
    clips = current_scenario_clips(document)
    if clip not in clips:
        raise HTTPException(409, "이전 시나리오의 클립입니다. 현재 시나리오에서 클립을 선택하세요.")
    if clip.get("productionPlanVersion") is not None and (
            document.get("planStatus") != "confirmed" or clip["productionPlanVersion"] != document.get("planVersion")):
        raise HTTPException(409, "기획이 변경됐습니다. 새 기획으로 만든 시나리오 장면을 클립에 추가하세요.")
    frame = clip.get("storyboardFrame")
    frame = frame if isinstance(frame, dict) else {}
    scenes = document["scenes"]
    scenario_job = clip.get("scenarioJobId")
    scene_index = clip.get("sceneIndex", frame.get("index"))
    current_scenario = not scenario_job or scenario_job == document.get("scenarioJobId")
    timeline = movie_timeline_clips(clips)
    position = next((i for i, row in enumerate(timeline) if movie_scene_key(row) == movie_scene_key(clip)), 0)
    prior_clip = timeline[position - 1] if position else None
    previous = None
    if not planned_start and clip.get("transition") == "continuous" and prior_clip:
        previous = prior_clip.get("observedOut")
    if not previous:
        previous = clip.get("precedingSceneEnd")
    if not previous and current_scenario and type(scene_index) is int and 0 < scene_index < len(scenes):
        preceding = scenes[scene_index - 1]
        previous = preceding.get("endingState") or (None if planned_start else preceding.get("prompt"))
    if not previous and type(scene_index) is not int and frame == {} and prior_clip:
        previous = prior_clip.get("outState") or (None if planned_start else prior_clip.get("prompt"))
    previous = " ".join(mask_dialogue(previous if isinstance(previous, str) else "").split())
    look = project_look(document)
    context = {**look, "lookSha256": look_digest(look), "previousVisual": previous[-520:],
               "projectId": project["id"], "clipId": clip_id}
    if planned_start:
        opening = clip.get("inState")
        if not opening and current_scenario and type(scene_index) is int and 0 <= scene_index < len(scenes):
            opening = scenes[scene_index].get("openingState")
        context["plannedOpening"] = opening.strip() if isinstance(opening, str) else ""
    if frame:
        context["storyboardLayout"] = {key: frame.get(key) for key in ("projectId", "boardId", "index")}
    if scenario_job:
        context["scenarioJobId"] = scenario_job
    if type(scene_index) is int and scene_index >= 0:
        context["sceneIndex"] = scene_index
    if clip.get("storyTransition") in ("cut", "continue"):
        context["storyTransition"] = clip["storyTransition"]
    if not planned_start and prior_clip and clip.get("transition") == "continuous":
        context["previousClipId"] = prior_clip["id"]
        context["previousAction"] = " ".join(mask_dialogue(prior_clip.get("prompt") or "").split())[:700]
        selected = prior_clip.get("selected") if adopted_clip_attempt(prior_clip) else None
        context["previousBoundary"] = {
            "jobId": selected, "startFrame": prior_clip.get("inFrame"),
            "frameCount": prior_clip.get("frames"),
        }
    if not planned_start and clip.get("transition") == "continuous" and not prior_clip:
        context["previousBoundary"] = {}
    if previs and not planned_start and (clip.get('storyTransition') == 'continue' or clip.get('transition') == 'continuous'):
        context['previousPrevis'] = {}
        if prior_clip:
            adopted = adopted_clip_attempt(prior_clip)
            candidates = [row for row in prior_clip.get('attempts', ())
                          if row.get('previsId') and type(row.get('mediaIndex')) is int and row['mediaIndex'] >= 0
                          and not row.get('superseded') and row.get('planVersion') == prior_clip.get('planVersion')]
            if candidates:
                previous_previs = next((row for row in candidates if adopted and
                                       row['previsId'] == adopted.get('previsId')), candidates[-1])
                context['previousPrevis'] = {'jobId': previous_previs['previsId'],
                                            'mediaIndex': previous_previs['mediaIndex'], 'clipId': prior_clip['id'],
                                            'carryCamera': clip.get('transition') == 'continuous'}
    if document.get("planStatus") != "confirmed":
        return context
    fields = clip
    if "characterIds" not in fields and current_scenario and type(scene_index) is int and 0 <= scene_index < len(scenes):
        scene = scenes[scene_index]
        if clip.get("title") == scene.get("title") and clip.get("prompt") == scene.get("prompt"):
            fields = scene
    active_cast = fields.get("characterIds")
    cast = [actor for actor in look["cast"] if active_cast is None or actor["id"] in active_cast]
    locations = look.get("locations", ())
    location_id = fields.get("locationId")
    location = (next((row for row in locations if row["id"] == location_id), None)
                if "locationId" in fields else locations[0] if len(locations) == 1 else None)
    context["cast"] = cast
    if location or "locationId" in fields:
        context["location"] = location
        context["setting"] = " · ".join(location[key] for key in ("name", "features", "timeOfDay")
                                       if location and location.get(key))
    if isinstance(active_cast, list):
        context["sceneCastConfirmed"] = True
        assigned = {actor.get("assetId") for actor in cast}
        worn = {ident for actor in cast for ident in actor.get("wardrobeAssetIds", ())}
        all_worn = {ident for actor in look["cast"] for ident in actor.get("wardrobeAssetIds", ())}
        backgrounds = {row["assetId"] for row in locations if row.get("assetId")}
        background = location.get("assetId") if location else None
        context["excludedAssetIds"] = [
            asset["id"] for asset in document["assets"]
            if (asset["role"] == "character" and asset["id"] not in assigned)
            or (asset["id"] in all_worn and asset["id"] not in worn)
            or ("location" in context and backgrounds and asset["role"] == "background"
                and asset["id"] != background)
        ]
    return context


def movie_previs_storyboard(root, context, aspect):
    from .movie_storyboard import storyboard_file
    from .spatial.spatial_guides import image_data_url

    link = context["storyboardLayout"]
    if link.get("projectId") != context["projectId"] or type(link.get("index")) is not int or (
            "sceneIndex" in context and link.get("index") != context["sceneIndex"]):
        raise ValueError("콘티와 클립의 장면이 일치하지 않습니다.")
    path, frame = storyboard_file(root, link["projectId"], link["boardId"], link["index"])
    if frame["aspect"] != aspect or (
            any(context.get(key) for key in ("cast", "visualStyle", "setting", "locations"))
            and frame.get("lookSha256") != context["lookSha256"]):
        raise ValueError("현재 기획 또는 화면 비율과 다른 콘티입니다.")
    return image_data_url(path, 768), frame["sha256"]


def cast_subjects(context, subjects):
    for actor in (context or {}).get("cast", ()):
        names = {name.casefold() for name in (actor["name"], *bilingual_person_names(actor["name"]))}
        matches = []
        for subject in subjects:
            label = (subject.get("label") or "").strip()
            if subject.get("kind") == "human" and (subject["id"] == actor.get("id") or names.intersection(
                    name.casefold() for name in (label, *bilingual_person_names(label)))):
                matches.append(subject["id"])
        if len(matches) == 1:
            yield actor, matches[0]


def project_wardrobe_defaults(context, subjects):
    """Map shared clothing only to cast already present in this execution."""
    return {subject: actor["wardrobe"] for actor, subject in cast_subjects(context, subjects) if actor.get("wardrobe")}


def project_asset_bindings(context, subjects, saved):
    if not context:
        return saved
    actors = list(cast_subjects(context, subjects))
    targets = {actor["assetId"]: subject for actor, subject in actors if actor.get("assetId")}
    wearers = {ident: subject for actor, subject in actors for ident in actor.get("wardrobeAssetIds", ())}
    background = (context.get("location") or {}).get("assetId")
    excluded = set(context.get("excludedAssetIds", ()))
    active_targets = set(targets.values())
    replaced = excluded | targets.keys() | wearers.keys()
    if background:
        replaced.add(background)
    return [
        *({"assetId": asset_id, "objectId": subject, "purpose": "cast"} for asset_id, subject in targets.items()),
        *({"assetId": asset_id, "objectId": subject, "purpose": "wear"} for asset_id, subject in wearers.items()),
        *([{"assetId": background, "objectId": None, "purpose": "environment"}] if background else []),
        *(row for row in saved if row.get("assetId") not in replaced
          and (row.get("purpose") != "cast" or row.get("objectId") not in active_targets)),
    ]


def previs_movie_direction(context, registry):
    return {
        "movieContinuity": movie_continuity_direction(context),
        **({"moviePlannedOpening": context["plannedOpening"]} if context.get("plannedOpening") else {}),
        "projectAppearanceDefaults": [
            {key: actor[key] for key in ("name", "appearance", "wardrobe", "wardrobeAssetIds") if key in actor}
            for actor, _ in cast_subjects(context, [row for row in registry if row.get("required")])
        ],
    }


def movie_continuity_direction(context):
    if not context:
        return ""
    lines = []
    planned = "plannedOpening" in context
    if planned:
        lines.append(
            "Stage this clip from its planned opening. Preserve its scripted actions, exact dialogue, "
            "speakers and timing, and its camera and lighting directions. Use its storyboard tile "
            "when provided for opening camera framing, screen positions and spatial relationships."
        )
    if previous := context.get("previousVisual"):
        lines.append("Previous scene for visual continuity only: " + previous)
        if context.get("storyTransition") == "continue" and not planned:
            lines.append("Begin in the preceding scene's ending state. Keep the poses, positions, emotions and prop ownership "
                         "unless this scene shows how they change. A camera cut may change the view while the action continues.")
        lines.append("Begin with this scene's action. Carry forward compatible positions, clothing and prop ownership. "
                     "Do not replay the previous scene or introduce its dialogue.")
    if style := context.get("visualStyle"):
        lines.append("Shared project visual style: " + style)
    if setting := context.get("setting"):
        lines.append("Shared setting where the scene takes place there: " + setting)
    return "\n".join(lines)
