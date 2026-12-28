"""Movie project storage and editing. Generation uses the existing shortform APIs."""
import hashlib
import json
import logging
import math
import re
import sqlite3
import subprocess
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from ai_video.korean_time import KST, now_kst, parse_as_kst
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from .movie_jobs import ASYNC_STAGES, MovieJobs, is_uuid, track_movie_job
from .movie_planning import (
    BRIEF_LIMIT, PLAN_GROUPS, PLAN_LIMIT, generate_movie_plan, planning_options, validate_plan,
)
from .movie_storyboard import render_storyboard, storyboard_file
from .movie_production import adopted_clip_attempt, look_digest, movie_timeline_clips, production_cast, project_look
from .policy.prompt_filter import PromptFilterError, check_prompt_injection
from .policy.work_settings import request_work_metadata
from .usage.ai_usage import MOVIE_MAKING, MOVIE_PLAN, MOVIE_SCENARIO
from .usage.stage_usage import STAGE_USAGE_SINK
from .usage.usage_registration import bind_usage_tenant, record_request_usage, registration_options
from .spatial.spatial_guides import GuideError
from .storage.media_archive import MediaExpired
from .video.media import inspect_video
from .video.adapters.replicate import HAPPYWAN_MODEL


FPS = 24
TOTAL_FRAMES = 60 * FPS
OUTPUT_SIZES = {"16:9": (1280, 720), "9:16": (720, 1280), "1:1": (720, 720),
                "3:4": (720, 960), "4:3": (960, 720)}
EXPORT_ID = re.compile(r"[a-f0-9]{32}")
log = logging.getLogger(__name__)


def validate_uuid(value):
    try:
        if str(UUID(value)) == value:
            return value
    except (ValueError, TypeError, AttributeError):
        pass
    raise HTTPException(422, "ID 형식을 확인하세요.")


async def read_document(request, *, allow_empty=False):
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 512_000:
            raise HTTPException(413, "프로젝트 저장 한도를 초과했습니다.")
    try:
        data = {} if allow_empty and not body else json.loads(body, parse_constant=lambda value: None)
    except (ValueError, RecursionError):
        raise HTTPException(422, "프로젝트 데이터 형식을 확인하세요.") from None
    if not isinstance(data, dict):
        raise HTTPException(422, "프로젝트 데이터 형식을 확인하세요.")
    return data


class MovieProjects:
    def __init__(self, root):
        self.root = Path(root)

    @contextmanager
    def connect(self):
        self.root.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.root / "projects.sqlite3")
        try:
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS projects (id TEXT PRIMARY KEY, revision INTEGER, document TEXT)")
                db.execute("""CREATE TABLE IF NOT EXISTS movie_revisions (
                    project_id TEXT NOT NULL, revision INTEGER NOT NULL, document TEXT NOT NULL,
                    action TEXT NOT NULL, saved_at TEXT,
                    PRIMARY KEY (project_id, revision))""")
                db.execute("""CREATE TABLE IF NOT EXISTS movie_exports (
                    project_id TEXT NOT NULL, export_key TEXT NOT NULL, revision INTEGER NOT NULL, saved_at TEXT NOT NULL,
                    PRIMARY KEY (project_id, export_key))""")
                yield db
        finally:
            db.close()

    def create(self):
        project_id = str(uuid4())
        document = {
            "title": "새 영화", "summary": "", "aspect": "16:9",
            "model": f"replicate_video/{HAPPYWAN_MODEL}", "scenes": [], "assets": [], "clips": [],
        }
        with self.connect() as db:
            payload = json.dumps(document, ensure_ascii=False)
            db.execute("INSERT INTO projects VALUES (?, 0, ?)", (project_id, payload))
            db.execute("INSERT INTO movie_revisions VALUES (?, 0, ?, 'created', ?)",
                       (project_id, payload, now_kst().isoformat()))
        return {"id": project_id, "jobId": project_id, "revision": 0, "document": document}

    def get(self, project_id):
        with self.connect() as db:
            row = db.execute("SELECT revision, document FROM projects WHERE id=?", (project_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "영화 프로젝트가 없습니다.")
        return {"id": project_id, "jobId": project_id, "revision": row[0], "document": json.loads(row[1])}

    def save(self, project_id, body):
        revision, document = body.get("revision"), body.get("document")
        if type(revision) is not int or not isinstance(document, dict):
            raise HTTPException(422, "프로젝트 버전과 문서를 확인하세요.")
        if (not isinstance(document.get("title"), str) or not 1 <= len(document["title"]) <= 120
                or not isinstance(document.get("summary"), str) or len(document["summary"]) > PLAN_LIMIT
                or not isinstance(document.get("brief", ""), str) or len(document.get("brief", "")) > BRIEF_LIMIT
                or document.get("aspect") not in tuple(OUTPUT_SIZES)):
            raise HTTPException(422, "프로젝트 제목·기획·화면 비율을 확인하세요.")
        for name, limit in (("scenes", 40), ("assets", 20), ("clips", 20)):
            rows = document.get(name)
            if not isinstance(rows, list) or len(rows) > limit or any(not isinstance(row, dict) for row in rows):
                raise HTTPException(422, "장면·에셋·클립 목록을 확인하세요.")
        previous = self.get(project_id)
        if previous["revision"] != revision:
            raise HTTPException(409, "다른 탭에서 프로젝트를 수정했습니다. 새로고침 후 다시 작업하세요.")
        prior = previous["document"]
        plan = document.get("plan")
        try:
            options = planning_options(document.get("planOptions", {}))
            if plan is not None:
                validate_plan(plan, document["assets"])
            changed = any(document.get(key) != prior.get(key) for key in
                          ("plan", "planOptions", "brief", "title", "assets"))
            confirm = body.get("confirmPlan", False)
            if type(confirm) is not bool:
                raise ValueError("기획 확정 요청 형식을 확인하세요.")
            state = "draft" if changed or not plan else prior.get("planStatus", "draft")
            if confirm:
                if plan is None:
                    raise ValueError("확정할 기획안을 먼저 작성하세요.")
                validate_plan(plan, document["assets"], target_duration=options["targetDuration"])
                state = "confirmed"
                names = [" ".join(actor["name"].split()).casefold() for actor in plan["characters"]]
                if len(set(names)) != len(names):
                    raise ValueError("배역마다 서로 다른 이름을 지정하세요.")
                assignments = production_cast({**document, "planStatus": state})
                for actor, assignment in zip(plan["characters"], assignments):
                    actor["assetId"] = assignment["assetId"]
                backgrounds = [asset["id"] for asset in document["assets"] if asset.get("role") == "background"]
                if len(plan["locations"]) == len(backgrounds) == 1 and not plan["locations"][0]["assetId"]:
                    plan["locations"][0]["assetId"] = backgrounds[0]
                document["summary"] = plan_summary(plan)
                document["scenarioDialogueSource"] = movie_dialogue_source(document)
            elif "scenarioDialogueSource" in prior:
                document["scenarioDialogueSource"] = prior["scenarioDialogueSource"]
            elif prior.get("planStatus") == "confirmed":
                document["scenarioDialogueSource"] = movie_dialogue_source(prior)
            else:
                document.pop("scenarioDialogueSource", None)
            if plan is not None or prior.get("plan") is not None:
                document["planStatus"] = state
                document["planVersion"] = prior.get("planVersion", 0) + int(changed or state != prior.get("planStatus"))
            else:
                document.pop("planStatus", None)
                document.pop("planVersion", None)
            payload = json.dumps(document, ensure_ascii=False)
        except (ValueError, RecursionError) as error:
            raise HTTPException(422, str(error) if isinstance(error, ValueError)
                                else "프로젝트 문서 형식을 확인하세요.") from None
        with self.connect() as db:
            updated = db.execute("UPDATE projects SET revision=revision+1, document=? WHERE id=? AND revision=?",
                                 (payload, project_id, revision)).rowcount
            if not updated:
                raise HTTPException(409, "다른 탭에서 프로젝트를 수정했습니다. 새로고침 후 다시 작업하세요.")
            db.execute("INSERT OR IGNORE INTO movie_revisions VALUES (?, ?, ?, 'existing', NULL)",
                       (project_id, revision, json.dumps(prior, ensure_ascii=False)))
            db.execute("INSERT INTO movie_revisions VALUES (?, ?, ?, ?, ?)",
                       (project_id, revision + 1, payload, history_action(prior, document, confirm), now_kst().isoformat()))
        return {"id": project_id, "jobId": project_id, "revision": revision + 1, "document": document}

    def history(self, project_id, before):
        project = self.get(project_id)
        with self.connect() as db:
            db.execute("""INSERT OR IGNORE INTO movie_revisions
                SELECT id, revision, document, 'existing', NULL FROM projects WHERE id=?""", (project_id,))
            rows = db.execute("""SELECT revision, action, saved_at,
                       json_extract(document, '$.title'),
                       json_array_length(document, '$.scenes'), json_array_length(document, '$.clips')
                FROM movie_revisions WHERE project_id=? AND revision<? ORDER BY revision DESC LIMIT 21""",
                (project_id, before if before is not None else project["revision"] + 1)).fetchall()
            exports = db.execute("SELECT export_key, revision, saved_at FROM movie_exports WHERE project_id=?",
                                 (project_id,)).fetchall()
        return {
            "revisions": [{"revision": rev, "action": action, "savedAt": history_time(timestamp),
                           "title": title, "sceneCount": scenes, "clipCount": clips}
                          for rev, action, timestamp, title, scenes, clips in rows[:20]],
            "nextBefore": rows[19][0] if len(rows) > 20 else None,
            "exports": self.output_records(project_id, exports),
        }

    def output_records(self, project_id, exports):
        known_exports = {key: (revision, timestamp) for key, revision, timestamp in exports}
        files = sorted((path for path in (self.root / project_id).glob("*.mp4")
                        if EXPORT_ID.fullmatch(path.stem) and path.is_file()),
                       key=lambda path: path.stat().st_mtime, reverse=True)
        return [{**export_result(project_id, path.stem), "revision": known_exports.get(path.stem, (None,))[0],
                 "savedAt": history_time(known_exports[path.stem][1]) if path.stem in known_exports
                 else datetime.fromtimestamp(path.stat().st_mtime, KST).isoformat()} for path in files]

    def revision(self, project_id, revision):
        with self.connect() as db:
            row = db.execute("SELECT document FROM movie_revisions WHERE project_id=? AND revision=?",
                             (project_id, revision)).fetchone()
        if row is None:
            raise HTTPException(404, "저장된 프로젝트 버전이 없습니다.")
        return {"revision": revision, "document": json.loads(row[0])}

    def record_export(self, project_id, key, revision):
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO movie_exports VALUES (?, ?, ?, ?)",
                       (project_id, key, revision, now_kst().isoformat()))


def history_time(timestamp):
    return parse_as_kst(timestamp).isoformat() if timestamp else None


def saved_movie_jobs(document):
    jobs = {}

    def add(stage, child_id, state, clip_id=None, media_index=None):
        if is_uuid(child_id):
            jobs[(stage, child_id)] = {"stage": stage, "childJobId": child_id, "state": state,
                                      "clipId": clip_id, "mediaIndex": media_index}

    add("scenario", document.get("scenarioJobId"), "completed")
    board = document.get("storyboard")
    if isinstance(board, dict):
        add("storyboard", board.get("id"), "completed")
    for clip in document["clips"]:
        attempts = clip.get("attempts")
        if not isinstance(attempts, list):
            continue
        for attempt in attempts:
            if not isinstance(attempt, dict):
                continue
            state = attempt.get("state")
            index = attempt.get("mediaIndex")
            add("previs", attempt.get("previsId"), "completed" if type(index) is int and index >= 0 else state,
                clip.get("id"), index)
            add("video", attempt.get("videoId"), state, clip.get("id"))
    return jobs


def movie_job_page(project, projects, ledger, service, manager, before):
    rows, cursor, known = ledger.page(project["jobId"], before)
    document = project["document"]
    saved = saved_movie_jobs(document)
    titles = {clip["id"]: clip.get("title") for clip in document["clips"] if is_uuid(clip.get("id"))}
    updates, jobs = [], []
    for _, operation, stage, clip_id, state, child_id, code, started, updated in rows:
        snapshot = saved.get((stage, child_id), {})
        if child_id and stage in ASYNC_STAGES and state in {"submitted", "queued", "preparing", "running"}:
            store = getattr(service if stage == "previs" else manager, "store", None)
            live = (store.get(child_id, 2**63 - 1) if stage == "previs" else store.get(child_id)) if store else None
            resolved = (live or {}).get("state") or snapshot.get("state")
            if resolved and resolved != state:
                state = resolved
                updated = now_kst().isoformat()
                updates.append((state, updated, operation))
        jobs.append({"operationId": operation, "stage": stage, "clipId": clip_id or snapshot.get("clipId"),
                     "childJobId": child_id, "state": state, "httpStatus": code,
                     "mediaIndex": snapshot.get("mediaIndex"), "startedAt": history_time(started), "updatedAt": history_time(updated)})
    ledger.sync(updates)
    if before is None:
        jobs.extend(item for key, item in saved.items() if key not in known)
        for output in projects.output_records(project["jobId"], ()):
            key = output["url"].rsplit("/", 1)[-1]
            if ("export", key) not in known:
                jobs.append({"stage": "export", "childJobId": key, "clipId": None, "state": "completed",
                             "updatedAt": output["savedAt"]})
    for job in jobs:
        clip_id = job["clipId"]
        job["clipTitle"] = titles.get(clip_id) if is_uuid(clip_id) else None
    return {"jobId": project["jobId"], "revision": project["revision"], "jobs": jobs, "nextBefore": cursor}


def history_action(prior, document, confirm):
    if confirm:
        return "plan_confirmed"
    for field, action in (("storyboard", "storyboard"), ("scenes", "scenario"), ("plan", "plan"), ("assets", "assets")):
        if document.get(field) != prior.get(field):
            return action
    old_clips = {clip.get("id"): clip for clip in prior["clips"] if isinstance(clip.get("id"), str)}
    clips = document["clips"]
    if any(old_clips.get(clip["id"], {}).get("attempts") != clip.get("attempts")
           for clip in clips if isinstance(clip.get("id"), str) and clip["id"] in old_clips):
        return "production"
    return "editing" if prior["clips"] != clips else "saved"


def movie_dialogue_source(document):
    return "\n".join(part for part in (
        document.get("brief", "").strip(),
        document.get("planOptions", {}).get("requirements", "").strip(),
    ) if part)


def plan_summary(plan):
    sections = [
        plan["logline"], "시놉시스: " + plan["synopsis"],
        "기획 의도: " + plan["planningIntent"],
        "장르·스타일: " + ", ".join(plan["genres"]) + " / " + plan["visualStyle"],
        "등장인물: " + ", ".join(f'{row["name"]} ({row["role"]})' for row in plan["characters"]),
        "장소: " + ", ".join(row["name"] for row in plan["locations"]),
        "핵심 소품: " + ", ".join(row["name"] for row in plan["props"]),
        "감정 흐름: " + " → ".join(plan["emotionFlow"]),
        "음향 방향: " + plan["audioDirection"]["dialogueStyle"],
        "이야기 전개:",
        *(f'{row["title"]} ({row["estimatedDuration"]}초) - {row["description"]}'
          for row in plan["storyBeats"]),
    ]
    return "\n".join(sections)[:PLAN_LIMIT]


def asset_snapshots(manager, ids):
    from .assets.asset_object_bindings import registered_character_gender
    from .assets.character_profiles import for_asset, pin_character_profiles

    if not isinstance(ids, list) or len(ids) > 20:
        raise HTTPException(422, "에셋은 최대 20개까지 등록할 수 있습니다.")
    result = []
    for asset_id in dict.fromkeys(validate_uuid(value) for value in ids):
        try:
            asset, path = manager.assets.get(asset_id)
            with path.open("rb") as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
        except (OSError, ValueError):
            raise HTTPException(404, f"보관된 에셋을 찾을 수 없습니다. {asset_id}") from None
        snapshot = {"id": asset_id, "sha256": digest, "role": asset.get("role"),
                    "label": asset.get("label") or asset.get("name") or asset_id}
        if asset.get("role") == "character":
            profile = for_asset(asset, pin_character_profiles({}, [{**asset, "path": path}]))
            if gender := registered_character_gender({**asset, "characterProfile": profile}):
                snapshot["gender"] = gender
        if asset.get("sourceKind") == "shared_stylesheet":
            snapshot["stylesheetId"] = asset["stylesheet"]["id"]
        result.append(snapshot)
    return result


def timeline(document):
    items = []
    prior = None
    for clip in movie_timeline_clips(document["clips"]):
        attempt = adopted_clip_attempt(clip)
        if attempt is None:
            raise HTTPException(422, "모든 클립에서 현재 계획에 맞는 완료 영상을 하나씩 선택하세요.")
        chosen = attempt["videoId"]
        if clip.get("transition") == "continuous" and (
                not prior or
                prior != (attempt.get("previousVideo"), attempt.get("previousState") or "", attempt.get("previousEnd"))):
            raise HTTPException(422, "앞 클립의 채택 버전 또는 종료 상태가 바뀌었습니다. 연속 클립을 다시 제작하세요.")
        start, length = clip.get("inFrame"), clip.get("frames")
        if type(start) is not int or type(length) is not int or start < 0 or length <= 0 or start + length > 60 * FPS:
            raise HTTPException(422, "편집에 사용할 시작점과 길이를 확인하세요.")
        items.append((validate_uuid(chosen), start, length))
        observed = clip.get("observedOut")
        prior = (chosen, observed.strip() if isinstance(observed, str) else "", start + length)
    if sum(item[2] for item in items) != TOTAL_FRAMES:
        raise HTTPException(422, "출력하려면 타임라인의 합계가 60초여야 합니다.")
    return items


def export_key(aspect, items):
    return hashlib.sha256(json.dumps([aspect, items]).encode()).hexdigest()[:32]


def export_result(project_id, key):
    return {"url": f"/api/movies/{project_id}/exports/{key}", "duration": 60}


def render_movie(sources, aspect, output):
    width, height = OUTPUT_SIZES[aspect]
    args, filters, streams = [], [], []
    for index, (path, start, length) in enumerate(sources):
        info = inspect_video(path)
        if start + length > math.floor(info["duration"] * FPS + 0.01):
            raise HTTPException(422, f"클립 {index + 1}의 편집 범위가 실제 영상 길이를 넘습니다.")
        seconds = length / FPS
        args.extend(("-i", str(path)))
        filters.append(f"[{index}:v]fps={FPS},trim=start_frame={start}:end_frame={start+length},"
                       f"setpts=PTS-STARTPTS,scale={width}:{height}:force_original_aspect_ratio=decrease:"
                       f"force_divisible_by=2,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1[v{index}]")
        audio = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "a:0",
                                         "-show_entries", "stream=index", "-of", "csv=p=0", str(path)], timeout=20)
        if audio.strip():
            filters.append(f"[{index}:a]aresample=48000,aformat=channel_layouts=stereo,"
                           f"atrim=start={start/FPS:.9f},asetpts=PTS-STARTPTS,"
                           f"apad,atrim=duration={seconds:.9f}[a{index}]")
        else:
            filters.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={seconds:.9f}[a{index}]")
        streams.append(f"[v{index}][a{index}]")
    filters.append("".join(streams) + f"concat=n={len(sources)}:v=1:a=1[v][a]")
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(f"{uuid4().hex}.partial.mp4")
    try:
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *args, "-filter_complex_threads", "1",
                        "-filter_complex", ";".join(filters), "-map", "[v]", "-map", "[a]",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                        "-movflags", "+faststart", str(temporary)], check=True, capture_output=True, timeout=300)
        if abs(inspect_video(temporary)["duration"] - 60) > 1 / FPS:
            raise HTTPException(422, "출력 길이가 60초와 일치하지 않습니다. 원본 클립을 확인하세요.")
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def movie_usage(service, request, body, job_type):
    body = bind_usage_tenant(request, body)
    try:
        context = {**request_work_metadata(body), **registration_options(body)}
    except ValueError as error:
        raise HTTPException(400, detail=str(error)) from None
    request_id = request.state.movie_operation_id
    receipts = []
    token = STAGE_USAGE_SINK.set(receipts.append)
    state = "failed"
    try:
        yield receipts.append
        state = "completed"
    finally:
        STAGE_USAGE_SINK.reset(token)
        record_request_usage(service, receipts, context, request_id=request_id,
                             job_type=job_type, state=state)


def create_movie_router(service, manager):
    from asyncio import Lock

    router = APIRouter(prefix="/api/movies", tags=["movies"])
    projects = MovieProjects(manager.root / "runtime" / "movie")
    ledger = MovieJobs(projects.root)
    render_lock = Lock()

    @router.post("", status_code=201)
    def create():
        return projects.create()

    @router.post("/assets/resolve")
    async def assets(request: Request):
        body = await read_document(request)
        return await run_in_threadpool(asset_snapshots, manager, body.get("ids"))

    @router.post("/{project_id}/plan")
    @track_movie_job("plan", root=projects.root)
    async def plan(project_id: str, request: Request):
        body = await read_document(request)
        brief = body.get("brief")
        if not isinstance(brief, str) or not 1 <= len(brief.strip()) <= BRIEF_LIMIT:
            raise HTTPException(422, f"기획 아이디어를 1~{BRIEF_LIMIT}자로 입력하세요.")
        project = await run_in_threadpool(projects.get, validate_uuid(project_id))
        document = project["document"]
        group, current = body.get("group"), document.get("plan")
        if group is not None and (not isinstance(group, str) or group not in PLAN_GROUPS or current is None):
            raise HTTPException(422, "기획안을 생성한 뒤 수정할 항목을 선택하세요.")
        try:
            options = planning_options(document.get("planOptions", {}))
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        if group is not None and current["targetDuration"] != options["targetDuration"]:
            raise HTTPException(422, "목표 러닝타임이 변경되었습니다. 전체 기획안을 다시 생성하세요.")
        assets = await run_in_threadpool(asset_snapshots, manager, [asset.get("id") for asset in document["assets"]])
        references = [{key: asset[key] for key in ("id", "role", "label")} for asset in assets]
        title = document["title"] if document["title"] != "새 영화" else None
        with movie_usage(service, request, body, MOVIE_PLAN) as usage_sink:
            return await generate_movie_plan(service, title=title, brief=brief.strip(), options=options,
                                             assets=references, current=current, group=group, usage_sink=usage_sink)

    @router.post("/{project_id}/storyboard")
    @track_movie_job("storyboard", root=projects.root)
    async def create_storyboard(project_id: str, request: Request):
        project_id = validate_uuid(project_id)
        document = (await run_in_threadpool(projects.get, project_id))["document"]
        body = await read_document(request, allow_empty=True)
        scenes = document["scenes"]
        if document.get("scenarioPlanVersion") is not None and (
                document.get("planStatus") != "confirmed" or document["scenarioPlanVersion"] != document.get("planVersion")):
            raise HTTPException(409, "기획의 배역·배경·의상이 변경됐습니다. 기획을 확정하고 시나리오를 다시 생성하세요.")
        if not scenes or any(not isinstance(scene.get("title"), str) or not scene["title"].strip()
                or not isinstance(scene.get("prompt"), str) or not scene["prompt"].strip()
                or not isinstance(scene.get("direction", ""), str) for scene in scenes):
            raise HTTPException(422, "모든 장면의 제목과 본문을 입력한 뒤 이미지 콘티를 생성하세요.")
        try:
            for scene in scenes:
                check_prompt_injection("\n".join((scene["title"], scene["prompt"], scene.get("direction", ""))))
            selected = await run_in_threadpool(asset_snapshots, manager, [asset.get("id") for asset in document["assets"]])
            assets = [
                await run_in_threadpool(manager.assets.get, asset["id"])
                for asset in selected if asset["role"] != "audio"
            ]
            with movie_usage(service, request, body, MOVIE_SCENARIO):
                return await render_storyboard(service, project_id, document, assets, manager.root)
        except PromptFilterError as error:
            raise HTTPException(error.status_code, str(error)) from None
        except GuideError as error:
            raise HTTPException(502, str(error)) from None
        except httpx.TransportError as error:
            log.warning("콘티 이미지 공급사 연결 실패 · project=%s · %s", project_id, type(error).__name__)
            raise HTTPException(502, "이미지 모델에 연결하지 못했습니다. 다시 시도하세요.") from None
        except (OSError, ValueError) as error:
            log.warning("콘티 이미지 처리 실패 · project=%s · %s", project_id, type(error).__name__)
            raise HTTPException(502, "콘티 이미지의 크기 또는 저장 상태를 확인하지 못했습니다.") from None

    @router.get("/{project_id}/storyboard/{board_id}/sheet")
    @router.get("/{project_id}/storyboard/{board_id}/frames/{index}")
    def storyboard_image(project_id: str, board_id: str, index: int | None = None):
        try:
            path, _ = storyboard_file(manager.root, project_id, board_id, index)
        except (OSError, ValueError):
            raise HTTPException(404, "저장된 콘티 이미지를 찾을 수 없습니다.") from None
        return FileResponse(path, media_type="image/png", headers={"cache-control": "private, no-store"})

    @router.get("/{project_id}")
    def load(project_id: str):
        project = projects.get(validate_uuid(project_id))
        document = project["document"]
        project["lookSha256"] = look_digest(project_look(document))
        try:
            key = export_key(document["aspect"], timeline(document))
        except HTTPException:
            return project
        if (projects.root / project_id / f"{key}.mp4").is_file():
            project["export"] = export_result(project_id, key)
        return project

    @router.get("/{project_id}/history")
    def history(project_id: str, before: int | None = None):
        if before is not None and not 0 <= before <= 2**63 - 1:
            raise HTTPException(422, "이력 버전 범위를 확인하세요.")
        return projects.history(validate_uuid(project_id), before)

    @router.get("/{project_id}/history/{revision}")
    def revision(project_id: str, revision: int):
        if not 0 <= revision <= 2**63 - 1:
            raise HTTPException(422, "이력 버전 범위를 확인하세요.")
        return projects.revision(validate_uuid(project_id), revision)

    @router.get("/{project_id}/jobs")
    def jobs(project_id: str, before: int | None = None):
        if before is not None and not 0 <= before <= 2**63 - 1:
            raise HTTPException(422, "영화 작업 조회 범위를 확인하세요.")
        return movie_job_page(projects.get(validate_uuid(project_id)), projects, ledger, service, manager, before)

    @router.put("/{project_id}")
    async def save(project_id: str, request: Request):
        body = await read_document(request)
        if body.get("confirmPlan") is True:
            document = body.get("document")
            rows = document.get("assets") if isinstance(document, dict) else None
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise HTTPException(422, "프로젝트 에셋 목록을 확인하세요.")
            document["assets"] = await run_in_threadpool(
                asset_snapshots, manager, [row.get("id") for row in rows],
            )
        project = await run_in_threadpool(projects.save, validate_uuid(project_id), body)
        project["lookSha256"] = look_digest(project_look(project["document"]))
        return project

    @router.post("/{project_id}/render")
    @track_movie_job("export", root=projects.root)
    async def render(project_id: str, request: Request):
        body = await read_document(request, allow_empty=True)
        project_id = validate_uuid(project_id)
        project = await run_in_threadpool(projects.get, project_id)
        document = project["document"]
        items = timeline(document)
        key = export_key(document["aspect"], items)
        output = projects.root / project_id / f"{key}.mp4"
        if not output.is_file():
            if render_lock.locked():
                raise HTTPException(409, "다른 영화의 출력이 진행 중입니다. 완료 후 다시 시도하세요.")
            async with render_lock:
                sources = []
                for index, (job_id, start, frames) in enumerate(items, 1):
                    job = manager.store.get(job_id)
                    asset = manager.result_asset(job) if job and job["state"] == "completed" else None
                    try:
                        if not asset:
                            raise FileNotFoundError
                        path = service.archive.path(asset["key"])
                    except (FileNotFoundError, MediaExpired):
                        raise HTTPException(410, f"클립 {index}의 원본이 만료되었거나 삭제되었습니다.") from None
                    sources.append((path, start, frames))
                try:
                    with movie_usage(service, request, body, MOVIE_MAKING) as usage_sink:
                        await run_in_threadpool(render_movie, sources, document["aspect"], output)
                        usage_sink({"provider": "local", "model": "ffmpeg", "modality": "video",
                                    "billing_unit": "job", "quantity": 1, "call_status": "completed"})
                except HTTPException:
                    raise
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                    log.exception("movie render failed project=%s", project_id)
                    raise HTTPException(422, "영화 출력을 완료하지 못했습니다. 원본 영상과 서버 인코더를 확인하세요.") from None
        await run_in_threadpool(projects.record_export, project_id, key, project["revision"])
        return export_result(project_id, key)

    @router.get("/{project_id}/exports/{key}")
    def export(project_id: str, key: str, download: bool = False):
        path = projects.root / validate_uuid(project_id) / f"{key}.mp4"
        if not EXPORT_ID.fullmatch(key) or not path.is_file():
            raise HTTPException(404, "출력 영상이 없습니다.")
        return FileResponse(path, media_type="video/mp4", filename="movie.mp4" if download else None,
                            headers={"cache-control": "private, no-store"})

    return router
