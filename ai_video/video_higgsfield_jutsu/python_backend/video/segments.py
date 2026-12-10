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

from ..ai_usage import report_usage, usage_row
from ..bgm import upload_music_reference
from .audio_controls import music_drives_lip_sync
from ..character_voice import (authored_performance_notes, render_wan_timed_dialogue,
                               spoken_cue_rows, timed_voice_overlaps)
from ..reference_audio import upload_reference_audio
from .camera_mp4 import REFERENCE_CLIP_SECONDS, reference_windows, split_reference_mp4, wan_reference_trace
from .errors import PromptLengthError, VideoError
from .media import inspect_video
from .policy import (WAN_CAMERA_ACTION_MP4_USE, WAN_CAMERA_ONLY_MP4_USE, WAN_CONTEXTUAL_MP4_USE,
                     WAN_MP4_STAGING_USE, wan_mp4_reference_rule, wan_silent_audio, wan_voice_rules)
from .results import LostLease, finish_video_audio
from .segment_direction import segment_visual_sections


def file_sha256(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def segment_prompt(delivery, full_prompt, start, end, duration, *, execution=None, has_video=True):
    """Use clip-local direction and spoken cues."""
    windows = reference_windows(duration)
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
    silence = [[max(left, start)-start, min(right, end)-start]
               for left, right in delivery.get("noSpeechIntervals", [])
               if left < end and right > start]
    prompt = full_prompt
    sections = {section["name"]: section["text"] for section in delivery.get("sections", [])}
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
            f"Output {end-start}s. All event times are local to this clip.",
            references,
        )
        if not replacements:
            local_references += f"\nOutput {end-start}s. All event times are local to this clip."
        prompt = prompt.replace(references, local_references, 1)
    spoken, _ = spoken_cue_rows(cues)
    voice = (
        render_wan_timed_dialogue(spoken, silence, synchronized=True) if spoken
        else (wan_silent_audio(end-start) if scoped and delivery.get("confirmedNoVocal") else "")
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
        opening = f"Generate {end-start}s following the authored brief and the reference role above. "
    elif reference_use == WAN_CAMERA_ACTION_MP4_USE:
        opening = f"Generate {end-start}s following the clip's camera and character actions from frame one. "
    elif reference_use == WAN_CAMERA_ONLY_MP4_USE:
        opening = f"Generate {end-start}s following the clip's camera from frame one. "
    else:
        opening = f"Generate {end-start}s starting at Video 1 frame one and continue its existing state. "
    intro = (f"Video 1 is the already-trimmed reference for source seconds {start}–{end}. {opening}"
             if has_video else f"Generate the {end-start}s clip covering source seconds {start}–{end} using the timed text and any supplied asset images. ")
    return (f"{intro}"
            f"Visual events and audio cues count from zero in this clip.\n\n"
            f"{prompt.strip()}\n\nCLIP AUDIO\n{voice}")


async def prepare_segments(self, job, update, inputs, ratio):
    options, metadata = job["options"], inputs.metadata
    duration = options["duration"]
    directory = inputs.model_reference.parent / "segments"
    directory.mkdir(parents=True, exist_ok=True)
    clips = (await asyncio.to_thread(split_reference_mp4, inputs.model_reference, directory, duration=duration)
             if inputs.sends_video else [])
    clip_paths = {(clip.start, clip.end): clip.path for clip in clips}
    parts = []
    for start, end in reference_windows(duration):
        path = clip_paths.get((start, end))
        prompt = segment_prompt(metadata.get("deliveryDirection") or {}, inputs.prepared["prompt"],
                                start, end, duration, execution=metadata.get("executionContract"),
                                has_video=path is not None)
        if len(prompt) > inputs.capabilities.prompt_limit:
            raise PromptLengthError(f"{start}–{end}초 구간의 영상 프롬프트가 한도를 초과합니다.")
        part = {"start": start, "end": end, "prompt": prompt}
        if path is not None:
            part.update(file=path.name, sha256=await asyncio.to_thread(file_sha256, path))
        parts.append(part)
    assets = [{"path": str(Path(a["path"]).resolve().relative_to(self.root.resolve())),
               "role": a["role"], "mediaType": a.get("mediaType", "image/jpeg")} for a in inputs.asset_files]
    delivery = metadata["referenceDelivery"]
    reference_kind = "segmented" if inputs.sends_video else None
    delivery.update(payloadStatus="prepared", referenceVideoKind=reference_kind,
                    referenceVideoSent=False, referenceClipSeconds=REFERENCE_CLIP_SECONDS)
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
        length = part["end"] - part["start"]
        args += ["-i", str(path)]
        filters.append(f"[{index}:v]fps=30,trim=duration={length},setpts=PTS-STARTPTS,setsar=1[v{index}]")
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
        raise VideoError("생성된 15초 구간을 하나의 MP4로 연결하지 못했습니다.") from error
    if abs(inspect_video(output)["duration"] - parts[-1]["end"]) > 1 / 30:
        raise VideoError("연결된 영상의 길이가 요청 길이와 다릅니다.")


def extract_boundary_frame(previous, length, output):
    """Extract the last picture inside the same trimmed interval used by the join."""
    first_candidate = max(0, length * 30 - 15)
    try:
        output.unlink(missing_ok=True)
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(previous),
            "-an", "-vf", f"fps=30,trim=duration={length},select=gte(n\\,{first_candidate})",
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
    directory = folder / "segments"

    def checkpoint(**state):
        current = self.store.get(job_id)["metadata"]
        update(metadata={**current, "segmentedDelivery": delivery}, **state)

    # A process may stop after sending a billable request but before recording its ID.
    if any(part.get("state") == "submitting" and not part.get("taskId") for part in parts):
        update(state="failed", message="영상 구간의 접수 여부가 불확실해 자동 재전송을 중단했습니다.", lease=0)
        return

    images = None
    audio = []
    paths = []
    for index, part in enumerate(parts, 1):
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
            if paths:
                image_number = len(images) + 1
                next_direction = (
                    "Direct subsequent action and cuts from the user brief. Carry over the seat, contact and props only where consistent with it. "
                    if not has_video or reference_use in (WAN_CONTEXTUAL_MP4_USE, WAN_MP4_STAGING_USE)
                    else "Follow Video 1 and the timeline for subsequent action and any prescribed cut or change. "
                )
                hint = (
                    f"\n\nSEGMENT CONTINUITY\nImage {image_number} shows the final frame of the preceding generated "
                    "segment. For a shot that continues across the boundary, carry its framing, placement, "
                    "wardrobe, props and lighting into the opening. "
                    f"{next_direction}The image is visual continuity "
                    "reference only."
                )
                if image_number > client.capabilities.reference_image_limit:
                    part["continuityReference"] = {"status": "omitted", "reason": "image_limit"}
                elif len(part["prompt"]) + len(hint) > client.capabilities.prompt_limit:
                    part["continuityReference"] = {"status": "omitted", "reason": "prompt_limit"}
                else:
                    previous = parts[index - 2]
                    frame = directory / f"continuity-{index:03d}.jpg"
                    try:
                        await asyncio.to_thread(
                            extract_boundary_frame, paths[-1], previous["end"] - previous["start"], frame,
                        )
                    except VideoError:
                        part["continuityReference"] = {"status": "omitted", "reason": "frame_extraction_failed"}
                    else:
                        frame_url = await client.upload(frame, options["region"], media_type="image/jpeg")
                        segment_images = [*images, {"url": frame_url, "role": "continuity"}]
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
            if "voiceEnabled" in options:
                audio_args["generate_audio"] = options["voiceEnabled"]
            segment_audio = audio
            if music_drives_lip_sync(options):
                segment_audio = await upload_music_reference(
                    client, self.assets, options, start=part["start"], end=part["end"])
            part["state"] = "submitting"
            checkpoint(provider_id=None, state="submitting", message=f"영상 구간 {index}/{len(parts)} 제출 중")
            if has_video:
                wan_reference_trace(
                    job_id, job.get("source") or {}, reference, path,
                    source_sha256=(metadata.get("sourceIdentity") or {}).get("sha256"), reference_sha256=clip_sha256,
                    camera=metadata.get("cameraReference") or {},
                    image_count=len(segment_images), first_frame_count=0,
                    segment={"index": index, "start": part["start"], "end": part["end"]},
                )
            mode = "video" if has_video else "images" if segment_images else "text"
            task = await client.submit(url, "", max(2, part["end"]-part["start"]),
                                       options["resolution"], options["region"],
                                       reference_images=segment_images, reference_audio=segment_audio, reference_mode=mode,
                                       ratio=metadata["outputRatio"], final_prompt=part["prompt"], **audio_args)
            part.update(taskId=task, state="accepted")
            current = self.store.get(job_id)["metadata"]
            status = "accepted" if all(row.get("taskId") for row in parts) else "partially_accepted"
            update(provider_id=task, state="running", message=f"영상 구간 {index}/{len(parts)} 접수 완료",
                   metadata={**current, "segmentedDelivery": delivery, "referenceVideoSent": has_video,
                             "referenceDelivery": {**current["referenceDelivery"],
                                                   "payloadStatus": status, "referenceVideoSent": has_video}})
            logging.getLogger("uvicorn.error").info(
                "[wan-reference] job=%s · 구간 %d 접수 완료 · taskId=%s", job_id, index, task,
            )

        paths.append(result_path)
        if part.get("state") == "downloaded" and result_path.is_file():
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
                report_usage(save_usage, usage_row(
                    "dashscope", client.capabilities.model, {"usage": result.get("_usage")},
                    job_id=job_id, provider_request_id=result.get("_request_id"),
                    status=state.lower(), error_code=result.get("code"),
                ))
                if state != "SUCCEEDED":
                    part["state"] = state.lower()
                    checkpoint(state="failed", message=client.failure_message(result), lease=0)
                    return
                url = result.get("video_url")
                if not isinstance(url, str):
                    raise VideoError("영상 구간 결과 주소가 비어 있습니다.")
                temp = directory / f"{owner}-result-{index:03d}.mp4"
                try:
                    await client.download(url, temp, max_bytes=500 * 1024 * 1024)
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

    checkpoint(state="downloading", message="영상 구간을 순서대로 연결합니다.")
    await asyncio.to_thread(join_segments, paths, parts, candidate)
    voice = metadata.get("voiceContractValidation") or {}
    audio_delivery = await finish_video_audio(
        candidate, self.assets, options, voice_expected=bool(voice.get("utterances") or voice.get("performances")))
    if audio_delivery:
        current = self.store.get(job_id)["metadata"]
        update(metadata={**current, "audioDelivery": audio_delivery})
    await self._review_completed_video(job, owner, reference, candidate, folder, update)
    if not self.store.publish_result(job_id, owner, candidate, folder / "wan.mp4"):
        raise LostLease()
    self.result_asset(self.store.get(job_id))
