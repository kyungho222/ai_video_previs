"""Delivery of a continuous previs in provider-sized MP4 windows."""

import asyncio
from copy import deepcopy
import hashlib
import json
import logging
from pathlib import Path
import re
import subprocess
import time

from ..usage.ai_usage import report_usage, usage_row
from ..audio.audio_policy import is_music_performance
from ..audio.bgm import extract_music_reference, upload_music_reference
from .audio_controls import music_drives_lip_sync, wan_audio_control, wan_generates_audio
from ..audio.character_voice import (authored_performance_notes, render_wan_timed_dialogue,
                               spoken_cue_rows, timed_voice_overlaps)
from ..audio.reference_audio import upload_reference_audio
from .camera_mp4 import (REFERENCE_CLIP_FPS, REFERENCE_CLIP_SECONDS, reference_windows,
                         scene_reference_windows, split_reference_mp4, wan_reference_trace)
from .errors import PromptLengthError, VideoError, VideoGenerationRejected
from .media import inspect_video
from .policy import (WAN_CAMERA_ACTION_MP4_USE, WAN_CAMERA_ONLY_MP4_USE, WAN_CONTEXTUAL_MP4_USE,
                     WAN_MP4_STAGING_USE, wan_mp4_reference_rule, wan_silent_audio, wan_voice_rules)
from .results import LostLease, download_provider_result, finish_output_aspect, finish_video_audio
from .segment_direction import segment_visual_sections
from .prompt_sections import compress_hailuo_submission, finalize_submission_prompt
from ..storage.video_paths import VideoJobPaths
from .adapters.replicate import HAILUO_MODEL, hailuo_billing_usage
from .submission_diagnostics import log_object_delivery, verify_wardrobe_delivery


def file_sha256(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def scene_setting(scene):
    """Read explicit setting transitions, including legacy designs marked continue."""
    continuity = scene.get("continuity") or {}
    mode = continuity.get("mode")
    description = (scene.get("description") or "").strip()
    declared = re.match(r"^Setting:\s*([^.!?\n]+)", description, re.I)
    if declared:
        return (mode if mode in ("location_change", "time_jump") else None), declared[1].strip()
    transition = re.match(
        r"^(?:the\s+)?(?:location|setting|scene)\s+(?:changes?|shifts?|cuts?|returns?)\s+"
        r"(?:back\s+)?to\s+([^.!?\n]+)", description, re.I)
    if transition:
        return "location_change", transition[1].strip()
    if mode in ("location_change", "time_jump"):
        return mode, continuity.get("sourceQuote") or ""
    if scene.get("start") == 0:
        opening = re.split(r"[,;.!?\n]", description, maxsplit=1)[0]
        place = re.search(r"\b(?:on|in|at) (?:a|an|the) ([^:\"“”]+)$", opening, re.I)
        return None, place[1] if place else ""
    return None, ""


def boundary_transition(contract, start, duration):
    if not start or not contract:
        return None
    scale = duration / (contract.get("duration") or duration)
    for scene in contract.get("execution", {}).get("scenes", [])[1:]:
        if abs(scene["start"] * scale - start) <= .5 / REFERENCE_CLIP_FPS:
            return scene_setting(scene)[0]
    return None


def sequence_context(contract, delivery, duration):
    """Describe every shot on the global clock without importing other vocal cues."""
    contract = contract or {}
    timeline = contract.get("execution", {})
    scale = duration / (contract.get("duration") or duration)
    words = [cue["text"] for cue in delivery.get("vocalCueContract", []) if cue.get("text")]
    rows = []
    for scene in timeline.get("scenes", []):
        start, end = scene["start"], scene["end"]
        title = scene.get("title") or ""
        if any(line in title for line in words):
            title = ""
        actions = dict.fromkeys(
            track["action"] for track in timeline.get("tracks", [])
            if track.get("action") and track.get("start", end) < end and track.get("end", start) > start
        )
        camera = scene.get("camera") or {}
        details = [title, ", ".join(actions), camera.get("framing"), camera.get("movement")]
        mode, setting = scene_setting(scene)
        if mode:
            details.append(mode)
        if setting and not any(line in setting for line in words) and not re.search(r'["“”]', setting):
            details.append(setting)
        rows.append(f"{start * scale:g}–{end * scale:g}s " + " / ".join(filter(None, details)))
    return " → ".join(rows)


def clip_cues(delivery, start, end, windows):
    cues = []
    for original in delivery.get("vocalCueContract", []):
        exact = "start" in original and "end" in original
        left, right = (original["start"], original["end"]) if exact else original["sceneInterval"]
        def overlap(window):
            return max(0, min(right, window[1]) - max(left, window[0]))

        if max(windows, key=overlap) != (start, end) or overlap((start, end)) == 0:
            continue
        cue = {**original, "sceneInterval": [round(max(left, start)-start, 6), round(min(right, end)-start, 6)]}
        if exact:
            cue.update(start=cue["sceneInterval"][0], end=cue["sceneInterval"][1])
        cues.append(cue)
    return cues


def segment_prompt(delivery, full_prompt, start, end, duration, *, execution=None, has_video=True, windows=None):
    """Use clip-local direction and spoken cues."""
    clip_length = round(end - start, 6)
    source_range = f'{round(start, 6)}–{round(end, 6)}'
    if windows is None:
        windows = reference_windows(duration)
    if delivery.get('timingMode') == 'event':
        from .event_delivery import event_segment_prompt
        return event_segment_prompt(delivery, execution, windows, start, end, duration)
    cues = clip_cues(delivery, start, end, windows)
    silence = [[max(left, start)-start, min(right, end)-start]
               for left, right in delivery.get("noSpeechIntervals", [])
               if left < end and right > start]
    prompt = full_prompt
    sections = {section["name"]: section["text"] for section in delivery.get("sections", [])}
    if travel := sections.get("required_locomotion"):
        from ..previs.previs_reference import required_locomotion_direction
        local = required_locomotion_direction(execution, duration, (start, end), clip_local=True)
        prompt = prompt.replace(travel, f"REQUIRED LOCOMOTION\n{local}" if local else "", 1)
    for name, text in segment_visual_sections(delivery, execution, start, end, duration).items():
        prompt = prompt.replace(sections[name], text, 1)
    for name in ("voice_dialogue", "performance_notes"):
        if name in sections:
            prompt = prompt.replace(sections[name], "", 1)
    scoped = delivery.get("requestedReferenceUse") == WAN_MP4_STAGING_USE
    if scoped and full_prompt.count(wan_mp4_reference_rule(delivery)) != 1:
        raise VideoError("WAN 참조 정책이 다른 저장 작업입니다. 최신 제출 정보로 준비해 주세요.")
    if references := sections.get("references"):
        local_references, replacements = re.subn(
            r"(?m)^Output \d+(?:\.\d+)?s; times (?:are output seconds, already scaled|in seconds)\.$",
            f"Output {clip_length}s. All event times are local to this clip.",
            references,
        )
        if not replacements:
            local_references += f"\nOutput {clip_length}s. All event times are local to this clip."
        prompt = prompt.replace(references, local_references, 1)
    spoken, _ = spoken_cue_rows(cues)
    voice = (
        render_wan_timed_dialogue(spoken, silence, synchronized=True) if spoken
        else (wan_silent_audio(clip_length) if scoped and delivery.get("confirmedNoVocal") else "")
    )
    performances = [
        {**row, "start": max(row["start"], start)-start, "end": min(row["end"], end)-start}
        for row in delivery.get("vocalPerformances", [])
        if row["start"] < end and row["end"] > start
    ]
    if scoped and not delivery.get("confirmedNoVocal"):
        modes = {row.get("mode", "speech") for row in cues + performances}
        speakers = {speaker for row in cues + performances for speaker in row.get("speakers", [])}
        overlap = bool(timed_voice_overlaps(cues) or any(
            row.get("overlapGroup") or row.get("explicitJoint") or len(row.get("speakers", [])) > 1
            for row in cues + performances))
        languages = ({row.get("language") for row in cues + performances if row.get("mode") != "humming"}
                     if delivery.get("wanSpokenLanguageVersion") else None)
        voice = wan_voice_rules(modes, multiple=len(speakers) > 1, overlap=overlap,
                                languages=languages) + ("\n" + voice if voice else "")
    elif spoken:
        voice += ("\nSpeak only the assigned words. Within a shared scene window, follow cue order. "
                  "Layer distinct voices only for explicitly simultaneous cues or overlapping exact cue times.")
    elif performances:
        voice = "Perform only the specified non-dialogue vocal parts below. Invent no words."
    elif not scoped:
        voice = "No dialogue in this clip. Keep only requested non-speech audio."
    if scoped and "cast_assets" in sections:
        header, rows = sections["cast_assets"].split("\n", 1)
        cast = json.loads(rows)
        if isinstance(cast, list):
            active = {speaker for event in cues + performances for speaker in event.get("speakers", [])}
            for actor in cast:
                if actor.get("id") not in active:
                    actor.pop("voice", None)
            prompt = prompt.replace(sections["cast_assets"], header + "\n" +
                                    json.dumps(cast, ensure_ascii=False, separators=(",", ":")), 1)
    if performances:
        voice += "\nVOCAL PERFORMANCES (clip time)\n" + json.dumps(performances, ensure_ascii=False)
    notes = authored_performance_notes(cues)
    if notes:
        voice += "\nNON-SPOKEN PERFORMANCE NOTES\n" + json.dumps(notes, ensure_ascii=False)
    reference_use = delivery.get("requestedReferenceUse")
    if scoped:
        opening = ""
    elif reference_use == WAN_CONTEXTUAL_MP4_USE:
        opening = f"Generate {clip_length}s following the authored brief and the reference role above. "
    elif reference_use == WAN_CAMERA_ACTION_MP4_USE:
        opening = f"Generate {clip_length}s following the clip's camera and character actions from frame one. "
    elif reference_use == WAN_CAMERA_ONLY_MP4_USE:
        opening = f"Generate {clip_length}s following the clip's camera from frame one. "
    else:
        opening = f"Generate {clip_length}s starting at Video 1 frame one and continue its existing state. "
    intro = (f"Video 1 is the already-trimmed reference for source seconds {source_range}. {opening}"
             if has_video else f"Generate the {clip_length}s clip covering source seconds {source_range} using the timed text and any supplied asset images. ")
    part_number = windows.index((start, end)) + 1
    arc = sequence_context(execution, delivery, duration)
    sequence = (
        f"Part {part_number}/{len(windows)} of one {duration:g}s sequence. "
        "Use the full arc to pace this excerpt. Render only its assigned interval. "
        "Carry movement, emotional momentum and any requested soundtrack across cuts; preserve pulse, "
        "instrumentation and vocal character through authored changes. Start or resolve the performance "
        "only where the story calls for it.\n"
    )
    if arc:
        sequence += f"Whole sequence (global seconds, unspoken context only): {arc}\n"
    if boundary_transition(execution, start, duration):
        sequence += ("Open in this scene's specified setting and time of day, with its authored framing. "
                     "Carry character identity and musical phrasing across the transition.\n")
    cast = delivery.get("diagnostics", {}).get("castNormalization", {})
    if (cast.get("registeredCharacters") == 1 and cast.get("executionHumanCandidates") == 1
            and cast.get("unboundExecutionHumans") == []):
        sequence += ("Only one person exists throughout this sequence. Assign every on-screen performance "
                     "and prop action to that same person. Wider views reveal the setting, never additional "
                     "performers. Disregard extra people in continuity frames.\n")
    return (f"{sequence}{intro}"
            f"Visual events and audio cues count from zero in this clip.\n\n"
            f"{prompt.strip()}\n\nCLIP AUDIO\n{voice}")


async def prepare_segments(self, job, update, inputs, ratio):
    options, metadata = job["options"], inputs.metadata
    duration = options["duration"]
    directory = inputs.model_reference.parent / "segments"
    directory.mkdir(parents=True, exist_ok=True)
    execution = metadata.get('executionContract')
    direction = metadata.get('deliveryDirection') or {}
    cues = direction.get('vocalCueContract', [])
    if direction.get('timingMode') == 'event':
        cues = [cue for cue in cues if 'start' in cue and 'end' in cue]
    windows = scene_reference_windows(duration, execution, cues)
    if inputs.capabilities.max_sequence_duration and any(
            end - start < inputs.capabilities.min_duration for start, end in windows):
        # H3 requires at least four seconds, including the final segment.
        limit = inputs.capabilities.max_duration
        count = (duration + limit - 1) // limit
        bounds = [duration * index // count for index in range(count + 1)]
        windows = list(zip(bounds, bounds[1:]))
    clips = (await asyncio.to_thread(split_reference_mp4, inputs.model_reference, directory,
                                    duration=duration, windows=windows)
             if inputs.sends_video else [])
    clip_paths = {(clip.start, clip.end): clip.path for clip in clips}
    parts = []
    for start, end in windows:
        path = clip_paths.get((start, end))
        prompt = segment_prompt(direction, inputs.prepared['prompt'], start, end, duration,
                                execution=execution, has_video=path is not None, windows=windows)
        prompt, cleanup = finalize_submission_prompt(
            prompt, direction.get('vocalCueContract', ()), segmented=True,
            preserve_context=bool((metadata.get('vocalOverlap') or {}).get('unresolved')),
        )
        if inputs.capabilities.model == HAILUO_MODEL:
            prompt, _ = compress_hailuo_submission(
                prompt, limit=inputs.capabilities.prompt_limit,
                authored_prompt="\n".join(filter(None, (options.get("prompt"), options.get("scenePrompt")))),
                has_spoken_cues=any(cue.get("text") and cue.get("mode", "speech") == "speech"
                                    for cue in clip_cues(direction, start, end, windows)),
            )
        if len(prompt) > inputs.capabilities.prompt_limit:
            message = f"{start}–{end}초 구간의 영상 프롬프트가 한도를 초과합니다."
            if inputs.capabilities.model == HAILUO_MODEL:
                raise VideoGenerationRejected(message)
            raise PromptLengthError(message)
        part = {"start": start, "end": end, "prompt": prompt, "promptCleanup": cleanup}
        if path is not None:
            part.update(file=path.name, sha256=await asyncio.to_thread(file_sha256, path))
        parts.append(part)
    assets = [{"path": str(Path(a["path"]).resolve().relative_to(self.root.resolve())),
               "role": a["role"], "mediaType": a.get("mediaType", "image/jpeg"),
               "id": a.get("id"), "label": a.get("label") or a.get("name"),
               "sha256": a.get("sha256"),
               **({"wornStyleReferenceId": a["wornStyleReferenceId"]} if a.get("wornStyleReferenceId") else {})}
              for a in inputs.asset_files]
    delivery = metadata["referenceDelivery"]
    reference_kind = "segmented" if inputs.sends_video else None
    delivery.update(payloadStatus="prepared", referenceVideoKind=reference_kind,
                    referenceVideoSent=False, referenceClipSeconds=REFERENCE_CLIP_SECONDS,
                    segmentBoundaries=[end for _, end in windows[:-1]])
    update(metadata={
        **metadata, "referenceMode": inputs.mode, "referenceVideoSent": False,
        "referenceVideoKind": reference_kind, "outputRatio": ratio,
        "submittedPrompt": inputs.prepared["prompt"],
        "segmentedDelivery": {"parts": parts, "assets": assets},
    })
    return self.store.get(job["id"])


def join_segments(paths, parts, output):
    """Trim a provider result to each logical interval and concatenate picture and sound."""
    audio_streams = []
    for path in paths:
        try:
            audio_streams.append(bool(subprocess.check_output([
                "ffprobe", "-v", "error", "-select_streams", "a:0",
                "-show_entries", "stream=index", "-of", "csv=p=0", str(path),
            ], timeout=30).strip()))
        except (OSError, subprocess.SubprocessError) as error:
            raise VideoError("생성된 구간의 오디오를 확인할 수 없습니다.") from error
    include_audio = any(audio_streams)
    args, filters, streams = [], [], []
    for index, (path, part, audio) in enumerate(zip(paths, parts, audio_streams, strict=True)):
        frames = round((part['end'] - part['start']) * REFERENCE_CLIP_FPS)
        length = frames / REFERENCE_CLIP_FPS
        args += ["-i", str(path)]
        filters.append(f"[{index}:v]fps={REFERENCE_CLIP_FPS},trim=end_frame={frames},setpts=PTS-STARTPTS,setsar=1[v{index}]")
        if include_audio:
            if audio:
                filters.append(f"[{index}:a]aresample=48000,aformat=channel_layouts=stereo,"
                               f"apad,atrim=duration={length},asetpts=PTS-STARTPTS[a{index}]")
            else:
                filters.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={length}[a{index}]")
        streams.append(f"[v{index}]" + (f"[a{index}]" if include_audio else ""))
    filters.append("".join(streams) + f"concat=n={len(parts)}:v=1:a={int(include_audio)}[v]"
                   + ("[a]" if include_audio else ""))
    audio_options = ["-map", "[a]", "-c:a", "aac"] if include_audio else []
    try:
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-y", *args,
            "-filter_complex_threads", "1", "-filter_complex", ";".join(filters),
            "-map", "[v]", *audio_options, "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", str(output),
        ], check=True, capture_output=True, timeout=180)
    except (OSError, subprocess.SubprocessError) as error:
        raise VideoError("생성된 구간을 하나의 MP4로 연결하지 못했습니다.") from error
    if abs(inspect_video(output)["duration"] - parts[-1]["end"]) > 1 / REFERENCE_CLIP_FPS:
        raise VideoError("연결된 영상의 길이가 요청 길이와 다릅니다.")


def extract_boundary_frame(previous, length, output, *, fps=REFERENCE_CLIP_FPS):
    """Extract the last picture inside the same trimmed interval used by the join."""
    frames = round(length * fps)
    first_candidate = max(0, frames - 15)
    try:
        output.unlink(missing_ok=True)
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(previous),
            "-an", "-vf", f"fps={fps},trim=end_frame={frames},select=gte(n\\,{first_candidate})",
            "-fps_mode", "vfr", "-q:v", "2", "-update", "1", str(output),
        ], check=True, capture_output=True, timeout=60)
        if not output.is_file():
            raise VideoError("이전 영상 구간의 마지막 프레임을 찾을 수 없습니다.")
    except (OSError, subprocess.SubprocessError) as error:
        raise VideoError("이전 영상 구간의 마지막 프레임을 추출하지 못했습니다.") from error


async def run_segments(self, job, owner, reference, candidate, folder, update):
    options, job_id = job["options"], job["id"]
    client = self.adapter_for(options)
    metadata = job["metadata"]
    delivery = deepcopy(metadata["segmentedDelivery"])
    parts = delivery["parts"]
    reference_use = (metadata.get("deliveryDirection") or {}).get("requestedReferenceUse")
    directory = (reference.parent if reference is not None else folder) / "segments"

    def checkpoint(**state):
        current = self.store.get(job_id)["metadata"]
        update(metadata={**current, **({"wanBoundaryAgent": metadata["wanBoundaryAgent"]} if "wanBoundaryAgent" in metadata else {}), "segmentedDelivery": delivery}, **state)

    # A process may stop after sending a billable request but before recording its ID.
    if any(part.get("state") == "submitting" and not part.get("taskId") for part in parts):
        update(state="failed", message="영상 구간의 접수 여부가 불확실해 자동 재전송을 중단했습니다.", lease=0)
        return

    images = None
    audio = []
    share_music = (options.get("audioMode") == "generated" and options.get("voiceEnabled", True)
                   and not options.get("audioAssets") and not options.get("voiceClips")
                   and is_music_performance(options.get("prompt")))
    music_url = None
    reference_index = 0
    paths = []
    dialogue_windows = (metadata.get("deliveryDirection") or {}).get("dialogueAudioWindows")
    audio_control = metadata.get("wanAudioControl") or wan_audio_control(options, metadata)
    index = 1
    while index <= len(parts):
        part = parts[index - 1]
        retry = part.get("generationRetry")
        result_path = directory / f"result-{index:03d}.mp4"
        if not part.get("taskId"):
            if images is None:
                images = [
                    {"url": await client.upload(self.root / asset["path"], options["region"], media_type=asset["mediaType"]),
                     "role": asset["role"]}
                    for asset in delivery["assets"]
                ]
                if options.get("audioMode") != "bgm":
                    audio = await upload_reference_audio(client, self.assets, options.get("audioAssets", []), options["region"])
            segment_images = images
            has_video = bool(part.get("file"))
            transition = boundary_transition(metadata.get("executionContract"), part["start"], options["duration"])
            retry_continuity = (part.get("continuityReference") or {}).get("status") == "included"
            if paths and transition and not retry:
                part["continuityReference"] = {"status": "omitted", "reason": transition}
            elif paths and (not retry or retry_continuity):
                image_number = len(images) + 1
                next_direction = (
                    "Direct subsequent action and cuts from the user brief. Carry over the seat, contact and props only where consistent with it. "
                    if not has_video or options.get('timingMode') == 'event' or reference_use in (WAN_CONTEXTUAL_MP4_USE, WAN_MP4_STAGING_USE)
                    else "Follow Video 1 and the timeline for subsequent action and any prescribed cut or change. "
                )
                hint = (
                    f"\n\nSEGMENT CONTINUITY\nImage {image_number} shows the final frame of the preceding generated "
                    "segment. For a shot that continues across the boundary, carry its framing, placement, "
                    "wardrobe, props and lighting into the opening. "
                    f"{next_direction}Match returning people to the established cast. Ignore incidental "
                    "people absent from the cast; this frame cannot introduce new cast members."
                )
                if image_number > client.capabilities.reference_image_limit:
                    part["continuityReference"] = {"status": "omitted", "reason": "image_limit"}
                elif not retry and len(part["prompt"]) + len(hint) > client.capabilities.prompt_limit:
                    part["continuityReference"] = {"status": "omitted", "reason": "prompt_limit"}
                else:
                    previous = parts[index - 2]
                    frame = directory / f"continuity-{index:03d}.jpg"
                    try:
                        await asyncio.to_thread(
                            extract_boundary_frame, paths[-1], previous["end"] - previous["start"], frame,
                        )
                    except VideoError:
                        if retry:
                            raise
                        part["continuityReference"] = {"status": "omitted", "reason": "frame_extraction_failed"}
                    else:
                        frame_url = await client.upload(frame, options["region"], media_type="image/jpeg")
                        segment_images = [*images, {"url": frame_url, "role": "continuity"}]
                        if not retry:
                            part["prompt"] += hint
                        part["continuityReference"] = {
                            "status": "included", "imageIndex": image_number, "file": frame.name,
                            "previousSegment": index - 1,
                        }
            url = None
            if has_video:
                path = directory / part["file"]
                clip_sha256 = part.get("sha256")
                if clip_sha256 and await asyncio.to_thread(file_sha256, path) != clip_sha256:
                    raise VideoError("보관된 참조 영상 구간이 제출 준비 시점과 다릅니다.")
                url = await client.upload(path, options["region"])
            audio_args = {}
            if client.capabilities.provider == "wan":
                audio_args["generate_audio"] = wan_generates_audio(
                    audio_control, dialogue_windows, start=part["start"], end=part["end"])
            elif client.capabilities.model != HAILUO_MODEL and "voiceEnabled" in options:
                audio_args["generate_audio"] = options["voiceEnabled"]
            segment_audio = audio
            if music_drives_lip_sync(options):
                segment_audio = await upload_music_reference(
                    client, self.assets, options, start=part["start"], end=part["end"])
            elif share_music and paths and (not retry or (part.get("musicReference") or {}).get("sourceSegment")):
                # Reuse the first available performance throughout the song, including after a resume.
                while music_url is None and reference_index < len(paths):
                    earlier = parts[reference_index]
                    sample = directory / "music-reference.wav"
                    available = await extract_music_reference(
                        paths[reference_index], earlier["end"] - earlier["start"], sample)
                    reference_index += 1
                    if available:
                        music_url = await client.upload(sample, options["region"], media_type="audio/wav")
                if music_url:
                    hint = ("\nAudio 1 is the musical reference for the whole performance. Continue its melodic "
                            "motif, tempo, meter and groove at this excerpt's global position. Follow authored "
                            "musical changes and sing only the lyrics assigned to this excerpt.")
                    if not retry and len(part["prompt"]) + len(hint) > client.capabilities.prompt_limit:
                        raise PromptLengthError("구간 음악 참조 지시를 포함한 WAN 프롬프트가 한도를 초과합니다.")
                    segment_audio = [music_url]
                    if not retry:
                        part["prompt"] += hint
                    part["musicReference"] = {"sourceSegment": reference_index, "role": "melody_and_beat"}
                elif retry:
                    raise VideoError("재시도할 영상 구간의 음악 참조를 복원하지 못했습니다.")
                else:
                    part["musicReference"] = {"status": "omitted", "reason": "no_prior_audio_track"}
            before_cleanup = part['prompt']
            if 'promptCleanup' not in part:
                part['prompt'], part['promptCleanup'] = finalize_submission_prompt(
                    part['prompt'], (metadata.get('deliveryDirection') or {}).get('vocalCueContract', ()),
                    segmented=True,
                    preserve_context=bool((metadata.get('vocalOverlap') or {}).get('unresolved')),
                )
            if client.capabilities.provider == "wan" and not retry:
                from .wan_boundary import review_boundary
                media_types = (["reference_image"] * len(segment_images) + ["reference_video"] * int(bool(url))
                               + ["reference_audio"] * len(segment_audio or ()))
                part["prompt"], part["wanBoundaryReview"] = await review_boundary(
                    self, job, metadata, part["prompt"], delivery["assets"], media_types,
                    client.capabilities.prompt_limit, window=(part["start"], part["end"]), checkpoint=checkpoint)
            image_assets = delivery["assets"]
            if len(segment_images) > len(image_assets):
                image_assets = [*image_assets, {"role": "continuity"}]
            verify_wardrobe_delivery(metadata.get('deliveryDirection') or {}, part['prompt'], image_assets)
            from ..previs.event_trace import submission_trace
            from ..spatial.camera_reference import source_scene_reference
            if trace := submission_trace(source_scene_reference(self.service, job['source']) or {}, part['prompt'],
                                         window=[part['start'], part['end']], model=client.capabilities.model,
                                         before=before_cleanup, source_job_id=job['source'].get('jobId')):
                part['requiredEventTrace'] = trace
            part["state"] = "submitting"
            checkpoint(provider_id=None, state="submitting", message=f"영상 구간 {index}/{len(parts)} 제출 중")
            if client.capabilities.provider == "wan":
                wan_reference_trace(
                    job_id, job.get("source") or {}, image_count=len(segment_images), has_video=has_video,
                    segment={"index": index, "start": part["start"], "end": part["end"]},
                )
            mode = "video" if has_video else "images" if segment_images else "text"
            frames = round((part['end'] - part['start']) * REFERENCE_CLIP_FPS)
            provider_seconds = max(2, (frames + REFERENCE_CLIP_FPS - 1) // REFERENCE_CLIP_FPS)
            log_object_delivery(job_id, client.capabilities.provider, client.capabilities.model, part["prompt"],
                                metadata, image_assets, native_audio=audio_args.get("generate_audio", True),
                                reference_audio_count=len(segment_audio or ()),
                                segment={"index": index, "start": part["start"], "end": part["end"]})
            task = await client.submit(url, "", provider_seconds,
                                       options["resolution"], options["region"],
                                       reference_images=segment_images, reference_audio=segment_audio, reference_mode=mode,
                                       ratio=metadata.get('providerAspectRatio') or metadata['outputRatio'],
                                       final_prompt=part["prompt"], **audio_args)
            if trace:
                trace.update(status='accepted', providerTaskId=task)
            part.update(taskId=task, state="accepted", providerSeconds=provider_seconds)
            current = self.store.get(job_id)["metadata"]
            status = "accepted" if all(row.get("taskId") for row in parts) else "partially_accepted"
            update(provider_id=task, state="running", message=f"영상 구간 {index}/{len(parts)} 접수 완료",
                   metadata={**current, "segmentedDelivery": delivery, "referenceVideoSent": has_video,
                             "referenceDelivery": {**current["referenceDelivery"],
                                                   "payloadStatus": status, "referenceVideoSent": has_video}})
            logging.getLogger("uvicorn.error").info(
                "[video-model] 작업 %s · %s 구간 %d 접수 완료 · 공급사 작업 %s",
                job_id, client.capabilities.model, index, task,
            )

        if part.get("state") == "downloaded" and result_path.is_file():
            paths.append(result_path)
            index += 1
            continue
        deadline = time.monotonic() + 1200
        while True:
            result = await client.poll(part["taskId"], options["region"])
            state = result.get("task_status")
            if state in ("SUCCEEDED", "FAILED", "CANCELED", "UNKNOWN"):
                def save_usage(row):
                    if not part.get("usageRecorded"):
                        current = self.store.get(job_id)["metadata"]
                        part["usageRecorded"] = True
                        update(metadata={**current, "segmentedDelivery": delivery,
                                         "ai_usage": [*current.get("ai_usage", []), row]})
                provider = client.capabilities.provider
                model = client.capabilities.model
                metering = result.get("_usage")
                if model == HAILUO_MODEL and state == "SUCCEEDED":
                    metering = hailuo_billing_usage(
                        metering, duration=part["providerSeconds"], resolution=options["resolution"],
                        reference_seconds=part["end"] - part["start"] if part.get("file") else 0,
                    )
                report_usage(save_usage, usage_row(
                    "dashscope" if provider == "wan" else provider, model,
                    {"usage": metering}, video=True,
                    job_id=job_id, video_task_id=part["taskId"],
                    provider_request_id=result.get("_request_id") or part["taskId"],
                    status=state.lower(), error_code=result.get("code"), latency_ms=result.get("_latency_ms"),
                ))
                if (state == "FAILED" and not retry and not metadata.get("videoModelFallback")
                        and (result.get("provider_failure") or {}).get("retryable") is not False):
                    failed_task = part.pop("taskId")
                    message = client.failure_message(result)
                    part.update(state="queued", generationRetry={"failedTaskId": failed_task, "error": message})
                    part.pop("usageRecorded", None)
                    checkpoint(provider_id=None, state="queued", message=f"영상 구간 {index}/{len(parts)} 재시도 1/1")
                    logging.getLogger("uvicorn.error").info(
                        "[video-model] job=%s · 구간 %d 동일 모델 재시도 1/1 · 이전 작업=%s",
                        job_id, index, failed_task,
                    )
                    break
                if state == "FAILED" and model == HAILUO_MODEL:
                    raise VideoGenerationRejected(client.failure_message(result))
                if state != "SUCCEEDED":
                    part["state"] = state.lower()
                    checkpoint(state="failed", message=client.failure_message(result), lease=0)
                    return
                url = result.get("video_url")
                if not isinstance(url, str):
                    raise VideoError("영상 구간 결과 주소가 비어 있습니다.")
                temp = directory / f"{owner}-result-{index:03d}.mp4"
                try:
                    await download_provider_result(
                        client, url, temp, job_id=job_id,
                        owns_job=lambda: self.store.heartbeat(job_id, owner=owner),
                    )
                    checkpoint(state="running")
                    temp.replace(result_path)
                finally:
                    temp.unlink(missing_ok=True)
                part["state"] = "downloaded"
                checkpoint(state="running", message=f"영상 구간 {index}/{len(parts)} 저장 완료")
                break
            if state not in ("PENDING", "RUNNING") or time.monotonic() > deadline:
                raise VideoError("영상 구간의 기존 작업 ID로 상태 조회를 이어갑니다.")
            await asyncio.sleep(15)
        if part.get("state") == "downloaded":
            paths.append(result_path)
            index += 1

    checkpoint(state="downloading", message="영상 구간을 순서대로 연결합니다.")
    await asyncio.to_thread(join_segments, paths, parts, candidate)
    voice = metadata.get("voiceContractValidation") or {}
    audio_delivery = await finish_video_audio(
        candidate, self.assets, options, voice_expected=bool(voice.get("utterances") or voice.get("performances")),
        dialogue_windows=dialogue_windows, job_id=job_id, audio_source='joined_provider_segments',
        wan_control=audio_control if client.capabilities.provider == "wan" else None)
    if audio_delivery:
        current = self.store.get(job_id)["metadata"]
        update(metadata={**current, "audioDelivery": audio_delivery})
    await finish_output_aspect(self, job, candidate, update)
    await self._review_completed_video(job, owner, reference, candidate, folder, update)
    if not self.store.publish_result(job_id, owner, candidate, VideoJobPaths(self.root, job_id).result):
        raise LostLease()
    self.result_asset(self.store.get(job_id))
