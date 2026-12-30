const $ = id => document.getElementById(id);
const screen = $("screen");
const fps = 24;
const target = 60 * fps;
const statusReadLimit = 3;
const apiRoot = new URL("./api/", location.href);
const stages = ["planning", "story", "production", "editing", "jobs", "history"];
const formatTime = frames => (frames / fps).toFixed(2).replace(/\.?0+$/, "");
const endpoint = path => new URL(path, apiRoot).href;
const uuid = () => crypto.randomUUID?.() ?? Array.from(
  crypto.getRandomValues(new Uint8Array(16)), (byte, index) => {
    const value = index === 6 ? (byte & 15) | 64 : index === 8 ? (byte & 63) | 128 : byte;
    return ([4, 6, 8, 10].includes(index) ? "-" : "") + value.toString(16).padStart(2, "0");
  }
).join("");

let project;
let stage = "planning";
let storyView = "scenario";
let catalog = [];
let sheetPage;
let planDraft;
let planDraftSource;
let planSaveFeedback;
const storyRequests = new Map();
let selectedStoryRequest;
const sheetRoles = {character: "캐릭터", object: "사물·의상", background: "배경"};
let busy = false;
let pollTask;
let statusReadOffset = 0;
let needsRender = false;
let pendingSave = Promise.resolve();
let exportResult;
let historyPage;
let historyRevision;
let jobsPage;
const previsProgress = new Map();
const jobStates = {"previs-submitting": "프리비즈 접수 대기", previs: "프리비즈 생성 중", ready: "프리비즈 완료 · 영상 생성 가능", submitting: "영상 접수 대기",
  queued: "대기", preparing: "영상 준비 중", running: "영상 생성 중", submitted: "영상 접수",
  completed: "완료", failed: "실패", cancelled: "취소", expired: "원본 만료"};
const stopped = new Set(["completed", "failed", "cancelled", "expired"]);
const staleStoryboardMessage = "공용 배역·의상을 반영하려면 이미지 콘티를 다시 생성하세요.";
const doc = () => project.document;
const moviePath = () => "movies/" + project.id;

const usageSettingsKey = "movie-creator.usage-settings";
function usageSettings() {
  return {
    db_name: $("usage-db-name").value.trim() || undefined,
    chatbotid: $("usage-chatbot-id").value.trim() || undefined,
    mb_id: $("usage-member-id").value.trim() || undefined,
    usageLogEnabled: $("usage-enabled").checked,
  };
}
function initUsageSettings() {
  let saved;
  try {
    saved = JSON.parse(localStorage.getItem(usageSettingsKey));
  } catch { /* Use the default when browser storage is unavailable. */ }
  const settings = saved ?? {
    db_name: "dev_user",
    chatbotid: "651ac4ef-9f0f-44d4-9f54-1062bd0194ea",
    mb_id: "kyunghol",
  };
  $("usage-db-name").value = settings.db_name ?? "";
  $("usage-chatbot-id").value = settings.chatbotid ?? "";
  $("usage-member-id").value = settings.mb_id ?? "";
  $("usage-enabled").checked = settings.usageLogEnabled !== false;
  for (const id of ["usage-db-name", "usage-chatbot-id", "usage-member-id", "usage-enabled"]) {
    $(id).addEventListener("change", () => {
      try { localStorage.setItem(usageSettingsKey, JSON.stringify(usageSettings())); }
      catch { /* The current form remains available. */ }
    });
  }
}
initUsageSettings();

function el(tag, value, className) {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = value;
  if (className) node.className = className;
  return node;
}
function button(title, action, {primary = false, disabled = false, retrySave = false} = {}) {
  const node = el("button", title, primary ? "primary" : "");
  node.type = "button";
  node.disabled = disabled;
  node.addEventListener("click", () => execute(action, {retrySave}));
  return node;
}
function anchor(title, url) {
  const node = el("a", title, "button");
  node.href = url;
  return node;
}
function field(label, value, commit, options = {}) {
  const container = el("label", label, "field" + (options.full ? " full" : ""));
  const input = el(options.choices ? "select" : options.multiline ? "textarea" : "input");
  if (options.choices) {
    for (const [key, name] of options.choices) {
      const option = el("option", name);
      option.value = key;
      input.append(option);
    }
  } else if (options.number) {
    input.type = "number";
    input.min = options.min ?? 0;
    input.max = options.max ?? 60;
    input.step = options.integer ? "1" : "any";
  } else {
    input.maxLength = options.limit ?? 4000;
  }
  input.value = value ?? "";
  let savedValue = input.value;
  input.addEventListener("change", () => {
    if (input.validity.valid && input.value !== "") {
      const next = options.number ? Number(input.value) : input.value;
      const error = options.validate?.(next);
      if (error) {
        input.setCustomValidity(error);
        input.reportValidity();
        input.setCustomValidity("");
        input.value = savedValue;
        return;
      }
      commit(next);
    } else if (options.number && options.optional && input.value === "") {
      commit(undefined);
    } else if (!options.number) {
      commit(input.value);
    } else {
      input.reportValidity();
      input.value = savedValue;
      return;
    }
    savedValue = input.value;
    save().catch(showError);
    if (!busy) refreshSummary();
  });
  container.append(input);
  return container;
}
function panel(title, description) {
  const root = el("article", undefined, "panel");
  root.append(el("h2", title));
  if (description) root.append(el("small", description));
  return root;
}
function actions(...nodes) {
  const root = el("div", undefined, "actions");
  root.append(...nodes);
  return root;
}
function notice(message, failure = false) {
  const node = $("notice");
  node.hidden = !message;
  node.textContent = message;
  node.classList.toggle("error", failure);
}
const showError = error => notice(error.message, true);

async function request(path, body, method = body === undefined ? "GET" : "POST", trace, movieJob, timeout) {
  const dataSent = body === undefined ? undefined : JSON.stringify(body);
  const url = endpoint(path);
  trace?.({payload: dataSent, method, path: new URL(url).pathname, pending: true});
  let response, data;
  const headers = {};
  if (dataSent !== undefined) headers["Content-Type"] = "application/json";
  if (movieJob && project?.jobId) {
    headers["X-Movie-Job-Id"] = project.jobId;
    if (movieJob.clipId) headers["X-Movie-Clip-Id"] = movieJob.clipId;
  }
  try {
    response = await fetch(url, {
      method, cache: "no-store",
      signal: AbortSignal.timeout(timeout ?? (path.endsWith("/render") || path.endsWith("/storyboard") ? 325000 : 120000)),
      headers, ...(dataSent === undefined ? {} : {body: dataSent})
    });
    if (trace) {
      const raw = await response.text();
      try { data = JSON.parse(raw); } catch { data = {}; }
      trace({status: response.status, raw, pending: false});
    } else if (response.status !== 204) {
      data = await response.json().catch(error => {
        if (!(error instanceof SyntaxError)) throw error;
        return {};
      });
    }
  } catch (error) {
    if (error.name === "TimeoutError") {
      error = new Error(method === "GET" ? "서버 응답이 지연됩니다. 다시 조회합니다."
        : "서버 응답이 지연됩니다. 작업 관리에서 접수 여부를 확인하세요.", {cause: error});
      error.status = 408;
    }
    trace?.({status: response?.status, error: error.message, pending: false});
    throw error;
  }
  if (response.status === 204) return null;
  if (!response.ok) {
    const error = new Error(typeof data?.detail === "string" ? data.detail : data?.error || "요청 실패 (" + response.status + ")");
    error.status = response.status;
    throw error;
  }
  return data;
}

function remembered() {
  try { return JSON.parse(localStorage.getItem("movie-creator.projects") || "{}"); }
  catch { return {}; }
}
function remember() {
  const list = remembered();
  list[project.id] = doc().title;
  try { localStorage.setItem("movie-creator.projects", JSON.stringify(list)); } catch { /* URL stays available. */ }
}
function save({confirmPlan = false} = {}) {
  const current = project;
  const document = structuredClone(current.document);
  const task = pendingSave.catch(() => {}).then(async () => {
    $("saved").textContent = "저장 중";
    const saved = await request("movies/" + current.id, {revision: current.revision, document, confirmPlan}, "PUT");
    current.revision = saved.revision;
    current.lookSha256 = saved.lookSha256;
    if (current.document.planStatus === "confirmed" && saved.document.planStatus !== "confirmed") {
      planSaveFeedback = undefined;
    }
    current.document.planStatus = saved.document.planStatus;
    current.document.planVersion = saved.document.planVersion;
    if (confirmPlan) {
      current.document.summary = saved.document.summary;
      current.document.plan = saved.document.plan;
    }
    current.document.scenarioDialogueSource = saved.document.scenarioDialogueSource;
    refreshPlanStatus();
    if (current === project) remember();
    $("saved").textContent = "저장 완료";
  });
  pendingSave = task;
  task.catch(() => { $("saved").textContent = "저장 실패"; });
  return task;
}

async function execute(action, {retrySave = false} = {}) {
  if (busy) return;
  busy = true;
  screen.inert = true;
  notice("");
  try {
    await pollTask;
    await (retrySave ? pendingSave.catch(() => {}) : pendingSave);
    await action();
  } catch (error) {
    showError(error);
  } finally {
    busy = false;
    screen.inert = false;
    render();
  }
}

async function load(id) {
  project = await request("movies/" + id);
  planSaveFeedback = undefined;
  storyRequests.clear();
  selectedStoryRequest = undefined;
  storyView = "scenario";
  stage = "planning";
  historyPage = undefined;
  historyRevision = undefined;
  jobsPage = undefined;
  previsProgress.clear();
  statusReadOffset = 0;
  exportResult = project.export;
  history.replaceState(null, "", "#" + project.id);
  remember();
}
$("new-project").addEventListener("click", () => execute(async () => {
  const result = await request("movies", {});
  await load(result.id);
}));
$("projects").addEventListener("change", event => {
  const id = event.target.value;
  if (id) execute(() => load(id));
});
async function deleteProjectRequest(path) {
  try {
    await request(path, undefined, "DELETE");
  } catch (error) {
    if (error.status !== 408) throw error;
    notice("삭제 결과를 확인하고 있습니다.");
    try {
      await request(path, undefined, "GET", undefined, undefined, 8000);
    } catch (checkError) {
      if (checkError.status === 404) return;
    }
    throw new Error("삭제 완료 여부를 확인하지 못했습니다. 잠시 후 프로젝트를 새로고침해 확인하세요.");
  }
}

$("delete-project").addEventListener("click", async () => {
  if (!project || busy) return;
  const {id, document: {title}} = project;
  if (!confirm("‘" + title + "’ 프로젝트 이력과 전용 MP4를 삭제할까요? 에셋은 보관합니다. 삭제 후 복구할 수 없습니다.")) return;
  const control = $("delete-project");
  control.disabled = true;
  control.textContent = "프로젝트 삭제 중…";
  control.setAttribute("aria-busy", "true");
  try {
    await execute(async () => {
      notice("‘" + title + "’ 프로젝트를 삭제하고 있습니다.");
      await deleteProjectRequest("movies/" + id);
      const list = remembered();
      delete list[id];
      try { localStorage.setItem("movie-creator.projects", JSON.stringify(list)); } catch { /* URL still resets. */ }
      project = undefined;
      stage = "planning";
      history.replaceState(null, "", location.pathname + location.search);
      notice("프로젝트를 삭제했습니다.");
    });
  } finally {
    control.textContent = "프로젝트 삭제";
    control.removeAttribute("aria-busy");
    control.disabled = !project;
  }
});
$("back-to-top").addEventListener("click", () => {
  document.querySelector(".top .brand")?.focus({preventScroll: true});
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  window.scrollTo({top: 0, behavior: reduceMotion ? "instant" : "smooth"});
});
document.querySelectorAll("[data-stage]").forEach(node => {
  node.addEventListener("click", () => execute(async () => {
    stage = node.dataset.stage;
    if (stage === "history") await loadMovieHistory();
    if (stage === "jobs") await loadMovieJobs();
  }));
});

function refreshSummary() {
  $("project-title").textContent = project ? doc().title : "영화 프로젝트";
  if (!project) return;
  const frames = editingClips().reduce((total, clip) => total + clip.frames, 0);
  const progress = el("progress");
  progress.max = target;
  progress.value = frames;
  progress.setAttribute("aria-label", "편집 분량");
  const adopted = doc().clips.filter(clip => accepted(clip)).length;
  const output = $("movie-output");
  if (output) output.disabled = !canExport();
  const output60 = $("movie-output-60");
  if (output60) output60.disabled = !canExport60(editingClips());
  const timeline = $("movie-edit-timeline");
  if (timeline) updateEditingTimeline(timeline, editingClips());
  const bulkAdopt = $("movie-bulk-adopt");
  if (bulkAdopt) bulkAdopt.disabled = !doc().clips.some(videoForBulkAdoption);
  $("overview").replaceChildren(el("span", "편집 분량 " + formatTime(frames) + " / 60초"), progress,
    el("span", "채택 클립 " + adopted + " / " + doc().clips.length),
    el("span", usageSummary()));
}
function usageSummary() {
  const usage = new Map();
  doc().clips.flatMap(clip => clip.attempts).forEach(attempt => {
    (attempt.metering || []).forEach((row, index) => usage.set(row.id || attempt.videoId + "/" + index, row));
  });
  const rows = [...usage.values()];
  const costs = rows.filter(row => row.cost != null && Number.isFinite(Number(row.cost)));
  const credits = rows.reduce((sum, row) => sum + (Number(row.credits) || 0), 0);
  const spend = costs.reduce((sum, row) => sum + Number(row.cost), 0);
  return "영상 작업 비용 " + (costs.length ? "$" + spend.toFixed(4) : "미확인") +
    (credits ? " · " + credits + " 크레딧" : "");
}

function markChanged(clip) {
  clip.planVersion = (clip.planVersion ?? 0) + 1;
  clip.selected = null;
  exportResult = null;
}
function accepted(clip) {
  return clip.attempts.find(item => item.videoId && item.videoId === clip.selected &&
    item.state === "completed" && item.planVersion === clip.planVersion);
}
function activeAttempt(clip) {
  return clip.attempts.find(item => !stopped.has(item.state) && item.state !== "ready" && !item.superseded);
}
function videoRequestAvailable() {
  return !doc().clips.some(clip => clip.attempts.some(attempt =>
    attempt.state === "submitting" || (Boolean(attempt.videoId) && !stopped.has(attempt.state))));
}
function readyAttempt(clip) {
  return clip.attempts.findLast(item => item.state === "ready" && !item.superseded && item.planVersion === clip.planVersion);
}
function previousClip(clip) {
  const clips = editingClips();
  const index = clips.findIndex(item => sceneClipKey(item) === sceneClipKey(clip));
  return index > 0 ? clips[index - 1] : undefined;
}
function matchingBoundary(clip, attempt, previous = previousClip(clip), {allowTrim = false} = {}) {
  return clip.transition !== "continuous" || Boolean(previous && accepted(previous)?.videoId === attempt.previousVideo &&
    (attempt.previousState ?? "") === (previous.observedOut?.trim() ?? "") &&
    (allowTrim || attempt.previousEnd === previous.inFrame + previous.frames));
}
function editingClips({includeExcluded = false} = {}) {
  return productionClipGroups(doc().clips).map(group => {
    const active = group.filter(clip => clip.excludedFromEdit !== true);
    return active.find(clip => accepted(clip)) ?? active[0] ??
      (includeExcluded ? group.find(clip => accepted(clip)) ?? group[0] : undefined);
  }).filter(Boolean);
}
function canExport60(clips) {
  return clips.length > 0 && clips.every(clip => accepted(clip));
}
function canExport() {
  const clips = editingClips();
  const totalFrames = clips.reduce((sum, clip) => sum + clip.frames, 0);
  return clips.length > 0 && totalFrames <= target &&
    clips.every((clip, index) => Number.isInteger(clip.inFrame) && clip.inFrame >= 0 &&
      Number.isInteger(clip.frames) && clip.frames > 0 && clip.inFrame + clip.frames <= target &&
      accepted(clip) && matchingBoundary(clip, accepted(clip), clips[index - 1] ?? null, {allowTrim: true}));
}
function changeClip(clip, name, value) {
  if (clip[name] === value) return;
  clip[name] = value;
  markChanged(clip);
}
function media(url) {
  const node = el("video");
  node.src = url;
  node.controls = true;
  node.playsInline = true;
  node.preload = "none";
  return node;
}

function clipPreview(title, url, inline) {
  const preview = el(inline ? "section" : "details", undefined, "clip-preview");
  const player = media(url);
  player.setAttribute("aria-label", title);
  const hint = el("small", "미리보기를 재생하지 못했습니다. 원본 링크에서 파일을 확인하세요.", "error");
  hint.hidden = true;
  player.addEventListener("error", () => { hint.hidden = false; });
  if (inline) {
    player.preload = "metadata";
  } else {
    preview.addEventListener("toggle", () => {
      if (preview.open) player.preload = "metadata";
      else player.pause();
    });
  }
  preview.append(el(inline ? "h4" : "summary", title), player, hint, anchor(title + " 원본 열기", url));
  return preview;
}

function resultPlayback(label, url) {
  const disclosure = el("details", undefined, "result-playback");
  disclosure.append(el("summary", label));
  let player;
  disclosure.addEventListener("toggle", () => {
    if (!disclosure.open) {
      player?.pause();
      return;
    }
    if (player) return;
    player = media(url);
    player.setAttribute("aria-label", label);
    player.preload = "metadata";
    const error = el("small", "파일을 재생할 수 없습니다. 원본 링크에서 저장 상태를 확인하세요.", "error");
    error.hidden = true;
    player.addEventListener("error", () => { error.hidden = false; });
    player.addEventListener("play", () => {
      for (const other of screen.querySelectorAll(".result-playback video")) {
        if (other !== player && !other.paused) other.pause();
      }
    });
    disclosure.append(player, error);
  });
  return disclosure;
}

function latestClipResults(clip) {
  const hasPrevis = attempt => attempt?.previsId && Number.isInteger(attempt.mediaIndex);
  const video = clip.attempts.findLast(attempt => attempt.videoId && attempt.state === "completed");
  const previs = clip.attempts.findLast(hasPrevis);
  return {previs, video};
}

function adoptVideoButton(clip, attempt) {
  const selected = clip.selected === attempt.videoId && editingClips().includes(clip);
  return button(selected ? "채택됨" : "이 결과 채택", async () => {
    selectVideo(clip, attempt);
    await save();
  }, {disabled: selected || !canAdoptVideo(clip, attempt)});
}

function selectVideo(clip, attempt) {
  const key = sceneClipKey(clip);
  for (const other of doc().clips) {
    if (other !== clip && sceneClipKey(other) === key) other.selected = null;
  }
  if (clip.selected !== attempt.videoId) clip.observedOut = "";
  clip.selected = attempt.videoId;
  clip.excludedFromEdit = false;
  exportResult = null;
}

const previsStages = [
  [/^\[previs-mode\] 설계 시작/, "장면과 동작 설계 중"],
  [/^\[previs-registry\] 장면 설계 전 객체 목록/, "장면과 동작 설계 중"],
  [/^\[previs-blender-script\] Blender 상황 분석 \d/, "장면과 동작 설계 중"],
  [/^\[previs-blender-script\] Blender 코드 작성 요청/, "Blender 실행 코드 작성 중"],
  [/^\[previs-(?:adapter|validation)\] (?:Python 설계 보정|공통 장면 변환 완료|실행 전 AI 검증)/, "설계와 동작 검증 중"],
  [/^\[previs-runtime-repair\] 핵심 오류 보정|^\[previs-blender-script\] 코드 보정 \d/, "검증 결과에 따라 장면 보정 중"],
  [/^\[previs-scene\] Python 장면·동작·카메라 구성 시작|^\[previs-feedback\] 보정 설계로 Blender 장면 재실행 시작/, "Blender 장면 구성 중"],
  [/^\[previs-render\] 제출|^\[previs-blender-script\] Blender 코드 MCP 제출|^\[previs-finalize\] 장면 생성·검증 완료/, "프리비즈 렌더링 중"],
  [/^결과 파일을 서버에 저장합니다/, "프리비즈 파일 저장 중"],
];

function previsProgressLabel(event) {
  if (event.type !== "log" || typeof event.value !== "string") return "";
  return previsStages.find(([pattern]) => pattern.test(event.value))?.[1] ?? "";
}

async function readPrevisProgress(jobId) {
  const progress = previsProgress.get(jobId) ?? {cursor: -1, stages: []};
  const path = "jobs/" + encodeURIComponent(jobId) + "?waitSeconds=0";
  let job = await request(path + "&completeOnly=false&after=" + progress.cursor, undefined, "GET", undefined, undefined, 10000);
  if (!job) return null;
  // The archived completion event can have sequence 0 after the live stream expires.
  if (stopped.has(job.state) && !job.events?.some(row => row.type === "complete" || row.type === "error")) {
    job = await request(path, undefined, "GET", undefined, undefined, 10000);
    if (!job) return null;
  }
  for (const event of job.events ?? []) {
    if (Number.isInteger(event.sequence)) progress.cursor = Math.max(progress.cursor, event.sequence);
    const label = previsProgressLabel(event);
    if (label && label !== progress.stages.at(-1)) {
      progress.stages.push(label);
      if (progress.stages.length > 8) progress.stages.shift();
    }
  }
  progress.state = job.state;
  previsProgress.set(jobId, progress);
  return job;
}

function previsProgressView() {
  const view = el("div", undefined, "previs-progress");
  view.hidden = true;
  const status = el("small");
  status.setAttribute("role", "status");
  const history = el("details");
  history.append(el("summary", "프리비즈 진행 내역"), el("ol"));
  view.append(status, history);
  return view;
}

function refreshPrevisProgress(view, jobId) {
  view.dataset.previsJobId = jobId ?? "";
  const progress = previsProgress.get(jobId);
  view.hidden = !jobId;
  if (!jobId) return;
  const [status, history] = view.children;
  const stages = progress?.stages ?? [];
  const state = progress?.state;
  const label = stopped.has(state) ? (state === "completed" ? "프리비즈 결과 확인 완료" : "프리비즈 " + jobStates[state])
    : stages.at(-1) ?? "서버 실행 단계 확인 중";
  if (status.textContent !== label) status.textContent = label;
  history.hidden = stages.length === 0;
  const key = JSON.stringify(stages);
  if (history.dataset.stages !== key) {
    history.dataset.stages = key;
    history.lastElementChild.replaceChildren(...stages.map(value => el("li", value)));
  }
}

function refreshClipResults(slot, clip, results = latestClipResults(clip)) {
  const {previs, video} = results;
  const current = activeAttempt(clip) ?? clip.attempts.at(-1);
  const status = current ? jobStates[current.state] || current.state : "";
  const [statusLine, progress, previews] = slot.children;
  const [previsPane, videoPane] = previews.children;
  const [previsMedia, comparison, retry] = previsPane.children;
  statusLine.textContent = status && current.message ? status + " · " + current.message : status;
  statusLine.hidden = !status;
  refreshPrevisProgress(progress, current?.state === "previs" || previsProgress.has(current?.previsId) ? current.previsId : null);
  slot.hidden = !status && !previs && !video;
  comparison.hidden = !previs || !video || previs.previsId === video.previsId;
  retry.hidden = !previs && !stopped.has(current?.state);
  retry.querySelector("button").disabled = Boolean(activeAttempt(clip));
  const previsKey = JSON.stringify([previs?.previsId, previs?.mediaIndex]);
  if (previsMedia.dataset.previewKey !== previsKey) {
    previsMedia.dataset.previewKey = previsKey;
    previsMedia.replaceChildren(previs
      ? clipPreview("프리비즈 결과", endpoint("jobs/" + previs.previsId + "/media/" + previs.mediaIndex), true)
      : clipPreviewPlaceholder("프리비즈 결과", "생성된 프리비즈가 여기에 표시됩니다."));
  }
  const videoKey = JSON.stringify([video?.videoId, video?.actualModel,
    clip.selected, video && canAdoptVideo(clip, video)]);
  if (videoPane.dataset.previewKey === videoKey) return;
  videoPane.dataset.previewKey = videoKey;
  if (video) {
    const preview = clipPreview("생성 영상 결과", endpoint("video/jobs/" + video.videoId + "/video"), true);
    if (video.actualModel) preview.append(el("small", "실행 모델 " + video.actualModel));
    preview.append(actions(adoptVideoButton(clip, video)));
    videoPane.replaceChildren(preview);
  } else {
    videoPane.replaceChildren(clipPreviewPlaceholder("생성 영상 결과", "완료된 영상이 여기에 표시됩니다."));
  }
}

function previsRetryControl(clip) {
  const control = el("details");
  control.append(el("summary", "프리비즈 다시 생성"));
  const input = el("textarea");
  input.maxLength = 1500;
  const label = el("label", "프리비즈 보정 요청 (선택)", "field");
  label.append(input);
  control.append(label, actions(button("새 프리비즈 생성", async () => {
    const correction = input.value.trim();
    await preparePrevis(clip, {replace: latestClipResults(clip).previs, correction});
    notice("새 프리비즈 생성 요청을 접수했습니다.");
  })));
  return control;
}

function clipPreviewPlaceholder(title, message) {
  const node = el("section", undefined, "clip-preview");
  node.append(el("h4", title), el("small", message, "clip-preview-placeholder"));
  return node;
}

function canAdoptVideo(clip, attempt) {
  return attempt.planVersion === clip.planVersion && matchingBoundary(clip, attempt);
}

function videoForBulkAdoption(clip) {
  if (clip.excludedFromEdit || doc().clips.some(other => other.excludedFromEdit !== true &&
    sceneClipKey(other) === sceneClipKey(clip) && accepted(other))) return null;
  const {video} = latestClipResults(clip);
  return video && canAdoptVideo(clip, video) ? video : null;
}

async function adoptCompletedVideos() {
  const entries = [];
  for (const group of productionClipGroups(doc().clips)) {
    const entry = group.map(clip => ({clip, video: videoForBulkAdoption(clip)})).find(({video}) => video);
    if (entry) entries.push(entry);
  }
  if (!entries.length) return;
  for (const {clip, video} of entries) selectVideo(clip, video);
  await save();
  notice("완료 영상 " + entries.length + "개를 채택했습니다.");
}

async function setAssets(rows) {
  if (JSON.stringify(rows) === JSON.stringify(doc().assets)) return;
  doc().assets = rows;
  planDraftSource = undefined;
  if (doc().plan) {
    const retained = new Set(rows.map(row => row.id));
    for (const entity of [...doc().plan.characters, ...doc().plan.locations, ...doc().plan.props]) {
      if (entity.wardrobeAssetIds) entity.wardrobeAssetIds = entity.wardrobeAssetIds.filter(id => retained.has(id));
      for (const key of ["assetId", "voiceAssetId"]) {
        if (entity[key] && !retained.has(entity[key])) entity[key] = null;
      }
    }
  }
  doc().clips.forEach(markChanged);
  await save();
}

async function loadSheets(role, offset = 0) {
  const params = new URLSearchParams({role, offset, limit: 12});
  const result = await request("video/stylesheets?" + params);
  sheetPage = {...result, role, offset};
}

async function importSheet(stylesheetId) {
  const assets = doc().assets;
  const index = assets.findIndex(asset => asset.stylesheetId === stylesheetId);
  if (index < 0 && assets.length >= 10) throw new Error("공용 에셋은 최대 10개까지 추가할 수 있습니다.");
  const imported = await request("video/stylesheets/" + stylesheetId + "/import", {});
  const [snapshot] = await request("movies/assets/resolve", {ids: [imported.id]});
  if (index < 0) {
    if (!assets.some(asset => asset.id === snapshot.id)) await setAssets([...assets, snapshot]);
  } else {
    await setAssets(assets.map((asset, i) => i === index ? snapshot : asset));
  }
}

function sharedAssets() {
  const root = panel("공용 에셋", "DB 디자인시트에서 고른 캐릭터·사물·의상·배경을 프로젝트 클립에 적용합니다.");
  const selected = el("div", undefined, "stack asset-list");
  for (const asset of doc().assets) {
    const line = el("div", undefined, "asset-line");
    line.append(el("strong", (sheetRoles[asset.role] || asset.role || "에셋") + " · " + asset.label));
    const controls = actions();
    if (asset.stylesheetId) controls.append(button("다시 가져오기", () => importSheet(asset.stylesheetId)));
    controls.append(button("제거", () => setAssets(doc().assets.filter(row => row.id !== asset.id))));
    line.append(controls);
    selected.append(line);
  }
  root.append(selected);

  const groups = Object.entries(sheetRoles).map(([role, label]) => {
    const tab = button(label, () => loadSheets(role), {primary: sheetPage?.role === role});
    tab.setAttribute("aria-pressed", String(sheetPage?.role === role));
    return tab;
  });
  root.append(actions(...groups));
  if (sheetPage) {
    const list = el("div", undefined, "stack asset-list");
    if (!sheetPage.items.length) list.append(el("small", sheetPage.message || "등록된 에셋이 없습니다."));
    for (const item of sheetPage.items) {
      const picked = doc().assets.some(asset => asset.stylesheetId === item.id);
      const line = el("div", undefined, "asset-line");
      const details = el("div");
      details.append(el("strong", item.label || "이름 없음"));
      if (item.description) details.append(el("small", item.description));
      line.append(details, button(picked ? "선택됨" : item.hasImage ? "추가" : "이미지 없음",
        () => importSheet(item.id), {disabled: picked || !item.hasImage || item.enabled === false}));
      list.append(line);
    }
    root.append(list);
    if (sheetPage.offset || sheetPage.nextOffset != null) {
      root.append(actions(
        button("이전", () => loadSheets(sheetPage.role, sheetPage.offset - 12), {disabled: !sheetPage.offset}),
        button("다음", () => loadSheets(sheetPage.role, sheetPage.nextOffset), {disabled: sheetPage.nextOffset == null}),
      ));
    }
  }

  const manual = el("details");
  const editor = el("textarea");
  editor.value = doc().assets.map(asset => asset.id).join("\n");
  editor.setAttribute("aria-label", "공용 에셋 ID");
  manual.append(el("summary", "보관된 에셋 ID로 연결"), editor, actions(button("에셋 확정", async () => {
    const rows = await request("movies/assets/resolve", {ids: editor.value.split(/[\s,]+/).filter(Boolean)});
    await setAssets(rows);
  })));
  root.append(manual);
  return root;
}

const planOptionsLabels = {
  genre: "장르", visualStyle: "영상 스타일", cast: "등장인물", setting: "주요 장소",
  mood: "분위기", ending: "결말 방향", requirements: "추가 요구사항"
};

function refreshPlanStatus() {
  const status = $("plan-status");
  if (!status || !doc().plan) return;
  status.textContent = (doc().planStatus === "confirmed" ? "확정" : "초안") + " · 버전 " + doc().planVersion;
}

function planResult(generate) {
  const root = panel("기획 결과");
  if (planDraftSource !== doc().plan) {
    planDraftSource = doc().plan;
    planDraft = structuredClone(doc().plan);
  }
  const draft = planDraft;
  const status = el("small");
  status.id = "plan-status";

  function input(row, key, label, {list = false, count = false, long = false, choices} = {}) {
    const container = el("label", label, "field");
    const element = el(choices ? "select" : long ? "textarea" : "input");
    if (choices) {
      const displayChoices = [...choices];
      if (row[key] && !displayChoices.some(([value]) => value === row[key])) {
        displayChoices.push([row[key], row[key] + " · 연결 확인 필요"]);
      }
      for (const [value, name] of displayChoices) element.add(new Option(name, value));
    }
    if (count) { element.type = "number"; element.min = 1; element.step = 1; }
    element.value = list ? row[key].join(", ") : row[key] ?? "";
    element.addEventListener("input", () => {
      row[key] = list ? element.value.split(",").map(item => item.trim()).filter(Boolean)
        : count ? element.valueAsNumber : choices ? element.value || null : element.value.trim();
    });
    container.append(element);
    return container;
  }

  function fields(row, labels, choiceFields = {}) {
    const box = el("div", undefined, "fields");
    for (const [key, label] of Object.entries(labels)) {
      box.append(input(row, key, label, {
        choices: choiceFields[key], list: Array.isArray(row[key]),
        count: typeof row[key] === "number",
        long: ["synopsis", "planningIntent", "description"].includes(key),
      }));
    }
    return box;
  }

  function rerun(group) {
    return button(group === "world" ? "인물·장소·소품 및 연결 구간 재생성" : "항목 재생성", async () => {
      const scope = group === "world" ? "인물·장소·소품과 연결된 이야기 구간" : "이 항목";
      if (!confirm(scope + "을 Gemma 결과로 교체할까요? 저장하려는 수정 사항은 먼저 저장하세요.")) return;
      await generate(group);
    });
  }

  function section(title, group, ...content) {
    const box = el("details");
    box.append(el("summary", title), ...content, actions(rerun(group)));
    return box;
  }

  const overview = fields(draft, {
    title: "작품명", genres: "장르 (쉼표로 구분)", visualStyle: "영상 스타일", aspectRatio: "화면 비율",
    theme: "주제", mood: "분위기", logline: "로그라인", planningIntent: "기획 의도", synopsis: "시놉시스",
  }, {aspectRatio: ["16:9", "9:16", "1:1", "3:4", "4:3"].map(value => [value, value])});
  const links = role => [["", "연결 없음"], ...doc().assets.filter(asset => asset.role === role)
    .map(asset => [asset.id, asset.label])];
  const world = el("div", undefined, "stack plan-rows");
  const groups = [
    ["characters", "캐릭터", {name: "이름", role: "역할", appearance: "외형", wardrobe: "공용 의상", personality: "성격",
      relationships: "관계", motivation: "목적", emotionalArc: "감정 변화", assetId: "캐릭터 에셋",
      voiceAssetId: "보이스 에셋"}, {assetId: links("character"), voiceAssetId: links("audio")}],
    ["locations", "장소", {name: "이름", features: "특징", timeOfDay: "시간대", season: "계절",
      weather: "날씨", mood: "분위기", narrativeRole: "이야기에서의 역할", assetId: "배경 에셋"},
      {assetId: links("background")}],
    ["props", "소품", {name: "이름", quantity: "수량", narrativeRole: "이야기에서의 역할",
      assetId: "사물 에셋"}, {assetId: links("object")}],
  ];
  for (const [key, title, labels, choices] of groups) {
    for (const row of draft[key]) {
      world.append(el("h3", title + " · " + row.name + " (" + row.id + ")"), fields(row, labels, choices));
      if (key === "characters") {
        const wearables = doc().assets.filter(asset => asset.role === "object");
        if (wearables.length) {
          const wardrobe = el("details");
          wardrobe.append(el("summary", "착용할 의상 에셋"));
          for (const asset of wearables) {
            const label = el("label");
            const checkbox = el("input");
            checkbox.type = "checkbox";
            checkbox.checked = (row.wardrobeAssetIds ?? []).includes(asset.id);
            checkbox.addEventListener("change", () => {
              const selected = new Set(row.wardrobeAssetIds ?? []);
              if (checkbox.checked) selected.add(asset.id);
              else selected.delete(asset.id);
              row.wardrobeAssetIds = [...selected];
            });
            label.append(checkbox, " " + asset.label);
            const item = el("div");
            item.append(label);
            wardrobe.append(item);
          }
          world.append(wardrobe);
        }
      }
    }
  }
  if (!world.childElementCount) world.append(el("small", "기획에 정의된 인물·장소·소품이 없습니다."));

  const beats = el("div", undefined, "stack plan-rows");
  beats.append(input(draft, "emotionFlow", "전체 감정 흐름 (쉼표로 구분)", {list: true}));
  for (const beat of draft.storyBeats) {
    beats.append(el("h3", beat.order + ". " + beat.title), fields(beat, {
      title: "구간 제목", type: "구간 역할", estimatedDuration: "예상 소요 시간 (초)", description: "주요 사건",
      characterIds: "인물 ID (쉼표로 구분)", locationId: "장소", propIds: "소품 ID (쉼표로 구분)",
      startEmotion: "시작 감정", endEmotion: "종료 감정", cause: "이전 구간과의 인과",
      nextCondition: "다음 구간으로 이어지는 조건",
    }, {locationId: [["", "장소 없음"], ...draft.locations.map(row => [row.id, row.name])]}));
  }
  const audio = fields(draft.audioDirection, {
    dialogueStyle: "대사 활용", silence: "침묵", ambience: "환경음", effects: "효과음",
    musicMood: "배경음악 분위기", musicArc: "음악으로 전달할 감정 변화",
  });
  const feedback = el("p", planSaveFeedback?.message ??
    (doc().planStatus === "confirmed" ? "기획안이 확정됐습니다." : ""), "plan-feedback");
  feedback.setAttribute("role", "status");
  feedback.classList.toggle("error", Boolean(planSaveFeedback?.error));
  async function persist(confirmPlan) {
    const previous = doc().plan;
    feedback.textContent = confirmPlan ? "기획 확정 중…" : "기획 저장 중…";
    feedback.classList.remove("error");
    doc().plan = structuredClone(draft);
    try {
      await save({confirmPlan});
      planSaveFeedback = {message: confirmPlan ? "기획안이 확정됐습니다." : "기획안이 저장됐습니다."};
    } catch (error) {
      doc().plan = previous;
      planSaveFeedback = {message: error.message, error: true};
    }
  }
  const basic = section("작품 정보·시놉시스", "overview", overview);
  basic.open = true;
  const controls = actions(button("기획 수정 저장", () => persist(false), {retrySave: true}),
    button("기획 확정", () => persist(true), {primary: true, retrySave: true}));
  if (doc().planStatus === "confirmed") {
    controls.append(button("시나리오 단계로 이동", () => { stage = "story"; }));
  }
  const footer = el("div", undefined, "plan-actions");
  footer.append(controls, feedback);
  root.append(status, el("small", " · 목표 " + draft.targetDuration + "초"),
    basic, section("등장인물·장소·소품", "world", world),
    section("이야기 전개·감정 흐름", "beats", beats), section("음향 방향", "audio", audio),
    footer);
  return root;
}

function planning() {
  const root = panel("기획", "줄거리·인물·장소와 연출 방향을 정하고 프로젝트 공용 에셋을 확정합니다.");
  const fields = el("div", undefined, "fields");
  const modelChoices = catalog.map(item => [item.provider + "/" + item.model,
    item.label + (item.configured ? "" : " · 인증 필요")]);
  if (doc().model && !modelChoices.some(([value]) => value === doc().model)) {
    modelChoices.push([doc().model, doc().model.slice(doc().model.lastIndexOf("/") + 1) + " · 사용 여부 미확인"]);
  }
  fields.append(field("프로젝트 제목", doc().title, value => { doc().title = value.trim() || "새 영화"; }, {limit: 120}),
    field("화면 비율", doc().aspect, value => {
      doc().aspect = value;
      doc().clips.forEach(markChanged);
    }, {choices: ["16:9", "9:16", "1:1", "3:4", "4:3"].map(value => [value, value])}),
    field("영상 모델", doc().model ?? "", value => {
      doc().model = value;
      doc().clips.forEach(markChanged);
    }, {choices: [["", "서버 기본값"], ...modelChoices]}));
  root.append(fields);
  const brief = field("제작 요청", doc().brief, value => { doc().brief = value; },
    {multiline: true, full: true, limit: 1500});
  brief.querySelector("textarea").placeholder = "인물, 장소, 어떤 일이 벌어지는지 짧게 입력하세요.";
  const settings = el("details");
  const optionFields = el("div", undefined, "fields plan-rows");
  const options = doc().planOptions ||= {};
  optionFields.append(field("목표 러닝타임 (초)", options.targetDuration ?? 60, value => {
    options.targetDuration = value;
  }, {number: true, min: 10, max: 600, integer: true}), field("기획 화면 비율", options.aspectRatio, value => {
    options.aspectRatio = value;
  }, {choices: [["", "AI 자동"], ...["16:9", "9:16", "1:1", "3:4", "4:3"].map(value => [value, value])]}));
  for (const [key, label] of Object.entries(planOptionsLabels)) {
    const item = field(label, options[key], value => { options[key] = value; },
      {limit: {genre: 60, visualStyle: 120, mood: 200}[key] || 360});
    item.querySelector("input").placeholder = "AI 자동";
    optionFields.append(item);
  }
  settings.append(el("summary", "세부 기획 설정"), optionFields,
    el("small", "기획 러닝타임은 이야기 구간의 기준입니다. MP4는 편집한 길이로 최대 60초까지 출력합니다."));
  async function generate(group) {
    const idea = doc().brief?.trim();
    if (!idea) throw new Error("제작 요청을 입력하세요.");
    notice("Gemma가 기획안을 작성 중입니다.");
    const previous = doc().plan;
    const result = await request(moviePath() + "/plan", {...usageSettings(), brief: idea, group});
    if (!result.plan) throw new Error("구조화된 기획안을 받지 못했습니다. 서버 버전을 확인하세요.");
    doc().plan = result.plan;
    planSaveFeedback = undefined;
    try { await save(); }
    catch (error) { doc().plan = previous; throw error; }
    notice("기획 초안이 생성됐습니다.");
  }
  root.append(brief, settings, actions(button("생성", async () => {
    if (doc().plan && !confirm("현재 기획안을 새 기획안으로 교체할까요?")) return;
    await generate();
  }, {primary: true}), el("small", "Gemma")));
  if (!doc().plan && doc().summary) {
    root.append(field("기존 기획안", doc().summary, value => { doc().summary = value; }, {multiline: true, full: true}));
  }
  screen.append(root, sharedAssets());
  if (doc().plan) {
    screen.append(planResult(generate));
    refreshPlanStatus();
  }
}

function prettyBody(raw) {
  if (!raw) return "";
  try { return JSON.stringify(JSON.parse(raw), null, 2); }
  catch { return raw; }
}

function showStoryRequest() {
  const log = $("story-request");
  if (!log) return;
  const item = storyRequests.get(selectedStoryRequest);
  const picker = $("story-request-type");
  picker.replaceChildren(...[...storyRequests.keys()].map(label => new Option(label, label)));
  picker.value = selectedStoryRequest ?? "";
  picker.hidden = storyRequests.size < 2;
  const state = $("story-request-state");
  state.textContent = !item ? "시나리오 생성 또는 이미지 콘티 생성을 실행하면 이곳에 표시됩니다."
    : [item.method + " " + item.path, item.pending ? "응답 대기 중" : item.status ? "HTTP " + item.status : "연결 실패"].join(" · ");
  $("story-payload").textContent = prettyBody(item?.payload) || "아직 보낸 요청이 없습니다.";
  $("story-response").textContent = !item ? "아직 받은 응답이 없습니다."
    : item.pending ? "응답을 기다리는 중입니다."
      : item.error ? "응답을 읽지 못했습니다. " + item.error
        : prettyBody(item.raw) || "응답 본문이 비어 있습니다.";
}

function storyRequest(label, path, body) {
  selectedStoryRequest = label;
  const entry = {};
  storyRequests.set(label, entry);
  return request(path, body, "POST", update => {
    Object.assign(entry, update);
    showStoryRequest();
  }, {});
}

function storyRequestPanel() {
  const root = panel("요청 및 응답");
  root.id = "story-request";
  const picker = el("select");
  picker.id = "story-request-type";
  picker.setAttribute("aria-label", "확인할 시나리오 요청");
  picker.addEventListener("change", () => {
    selectedStoryRequest = picker.value;
    showStoryRequest();
  });
  const state = el("p", undefined, "muted");
  state.id = "story-request-state";
  state.setAttribute("role", "status");
  const views = el("div", undefined, "story-request-panes");
  for (const [title, id] of [["Payload", "story-payload"], ["Response", "story-response"]]) {
    const pane = el("section", undefined, "story-request-pane");
    const content = el("pre");
    content.id = id;
    content.tabIndex = 0;
    content.setAttribute("aria-label", title);
    pane.append(el("h3", title), content);
    views.append(pane);
  }
  root.append(actions(picker, state), views);
  return root;
}

function storySettings() {
  const summary = doc().summary.trim();
  if (!summary) throw new Error("기획안을 먼저 입력하세요.");
  return {...usageSettings(), title: doc().title, summary, duration: 60, aspect: doc().aspect};
}
function storyboardSignature() {
  return JSON.stringify([doc().aspect,
    doc().scenes.map(scene => [scene.title, scene.prompt, scene.direction ?? "",
      ...(scene.characterIds ? [scene.characterIds] : []),
      ...(Object.hasOwn(scene, "locationId") ? [scene.locationId] : [])]),
    doc().assets.map(asset => [asset.id, asset.sha256])]);
}
function storyboardLookSignature() {
  const plan = doc().planStatus === "confirmed" ? doc().plan : null;
  return JSON.stringify([plan?.visualStyle ?? "", plan?.characters ?? [], plan?.locations ?? []]);
}
function storyboardLookChanged(board) {
  return doc().planStatus === "confirmed" && Boolean(project.lookSha256)
    && board.lookSha256 !== project.lookSha256;
}
function currentStoryboard() {
  const board = doc().storyboard;
  return board?.signature === storyboardSignature() && !storyboardLookChanged(board) &&
    (board.lookSignature === undefined || board.lookSignature === storyboardLookSignature()) ? board : null;
}
function storyboardPath(boardId, resource, projectId = project.id) {
  return "movies/" + projectId + "/storyboard/" + boardId + "/" + resource;
}
function storyboardFrame(scene, board = currentStoryboard()) {
  if (!board) return undefined;
  const index = doc().scenes.indexOf(scene);
  if (index < 0 || !board.frames.some(frame => frame.index === index)) return undefined;
  return {projectId: project.id, boardId: board.id, index,
    ...(board.lookSha256 ? {lookSha256: board.lookSha256} : {})};
}
function sceneClipSeconds(scene) {
  const seconds = scene.durationSeconds;
  return Number.isInteger(seconds) && seconds >= 4 && seconds <= 15 ? seconds : undefined;
}
function newClip(scene, seconds = sceneClipSeconds(scene) ?? 15) {
  const sceneIndex = doc().scenes.indexOf(scene);
  return {id: uuid(), title: scene.title, prompt: scene.prompt, direction: scene.direction ?? "",
    storyboardFrame: storyboardFrame(scene),
    ...(scene.characterIds ? {characterIds: [...scene.characterIds]} : {}),
    ...(Object.hasOwn(scene, "locationId") ? {locationId: scene.locationId} : {}),
    ...(doc().scenarioPlanVersion === undefined ? {} : {productionPlanVersion: doc().scenarioPlanVersion}),
    scenarioJobId: doc().scenarioJobId, sceneIndex,
    storyTransition: scene.storyTransition,
    precedingSceneEnd: doc().scenes[sceneIndex - 1]?.endingState,
    duration: seconds, frames: seconds * fps, inFrame: 0,
    transition: sceneIndex > 0 && scene.storyTransition === "continue" ? "continuous" : "cut",
    inState: scene.openingState ?? "", outState: scene.endingState ?? "",
    planVersion: 0, selected: null, attempts: []};
}
function storyboardImage(path, alt, className) {
  const image = el("img", undefined, className);
  image.src = endpoint(path);
  image.alt = alt;
  image.loading = "lazy";
  return image;
}
function showStoryboardPreview(frame, title) {
  const dialog = $("storyboard-preview");
  const image = dialog.querySelector("img");
  image.alt = title + " 콘티 시작 구도";
  image.src = endpoint(storyboardPath(frame.boardId, "frames/" + frame.index, frame.projectId));
  dialog.showModal();
}
$("storyboard-preview").addEventListener("close", event => {
  event.currentTarget.querySelector("img").removeAttribute("src");
});
async function generateStoryboardImage() {
  if (doc().scenes.some(scene => !scene.title.trim() || !scene.prompt.trim())) {
    throw new Error("모든 장면의 제목과 본문을 먼저 입력하세요.");
  }
  notice("전체 장면을 한 장의 손그림 콘티로 생성 중입니다.");
  const signature = storyboardSignature();
  const lookSignature = storyboardLookSignature();
  const result = await storyRequest("이미지 콘티 생성", moviePath() + "/storyboard", usageSettings());
  if (!Array.isArray(result.frames) || result.frames.length !== doc().scenes.length) {
    throw new Error("콘티의 프레임 수가 장면 수와 일치하지 않습니다.");
  }
  if (doc().planStatus === "confirmed" && project.lookSha256 && result.lookSha256 !== project.lookSha256) {
    throw new Error("생성한 콘티의 배역·의상 정보가 현재 기획과 일치하지 않습니다. 프로젝트를 다시 열고 콘티를 생성하세요.");
  }
  doc().storyboard = {...result, signature, lookSignature};
  let linked = 0;
  for (const clip of doc().clips) {
    if (clip.productionPlanVersion !== undefined && clip.productionPlanVersion !== doc().scenarioPlanVersion) continue;
    const matches = doc().scenes.filter(scene => scene.title === clip.title && scene.prompt === clip.prompt
      && (scene.direction ?? "") === (clip.direction ?? ""));
    if (matches.length === 1) {
      clip.storyboardFrame = storyboardFrame(matches[0], doc().storyboard);
      if (matches[0].characterIds) clip.characterIds = [...matches[0].characterIds];
      else delete clip.characterIds;
      if (Object.hasOwn(matches[0], "locationId")) clip.locationId = matches[0].locationId;
      else delete clip.locationId;
      linked++;
    }
  }
  await save();
  notice(result.frames.length + "개 장면의 시작 프레임을 준비했습니다."
    + (linked ? " 기존 클립 " + linked + "개에도 연결했습니다." : ""));
}
async function generateScenario() {
  if (doc().scenes.length && !confirm("새 시나리오로 교체할까요? 이전 클립은 프로젝트 히스토리에서 확인할 수 있습니다.")) return;
  if (doc().plan && doc().planStatus !== "confirmed") throw new Error("캐릭터와 의상을 확인하고 기획을 확정하세요.");
  await pendingSave;
  const settings = storySettings();
  const originalRequest = doc().scenarioDialogueSource ?? (doc().plan
    ? [doc().brief, doc().planOptions?.requirements].filter(Boolean).join("\n").trim()
    : undefined);
  const requirements = (doc().scenarioRequirements ?? "").trim();
  const summary = requirements
    ? "공통 요청사항:\n" + requirements + "\n\n기획안:\n" + settings.summary
    : settings.summary;
  const result = await storyRequest("시나리오 생성", "shortform/scenario", {...settings,
    ...(originalRequest === undefined ? {} : {dialogueSource: originalRequest}),
    summary: summary.slice(0, 4000)});
  doc().scenes = result.scenes;
  doc().sessionId = result.sessionId;
  doc().scenarioJobId = result.job_id;
  doc().scenarioPlanVersion = result.movieProduction?.planVersion;
  doc().clips = [];
  delete doc().storyboard;
  exportResult = null;
  await save();
}

function sceneClipKey(item, sceneIndex = item.sceneIndex ?? item.storyboardFrame?.index, scenarioJobId = item.scenarioJobId) {
  if (!Number.isInteger(sceneIndex)) return JSON.stringify([item.id]);
  if (scenarioJobId && Number.isInteger(sceneIndex)) return JSON.stringify([scenarioJobId, sceneIndex]);
  return JSON.stringify([sceneIndex ?? null, item.title, item.prompt, item.direction ?? ""]);
}

function sceneAlreadyAdded(scene) {
  const key = sceneClipKey(scene, doc().scenes.indexOf(scene), doc().scenarioJobId);
  return doc().clips.some(clip => sceneClipKey(clip) === key);
}

async function addAllScenesToProduction() {
  const allScenes = doc().scenes.filter(scene => scene.prompt.trim());
  const scenes = allScenes.filter(scene => !sceneAlreadyAdded(scene));
  if (!scenes.length) {
    notice("모든 장면이 이미 제작 클립에 있습니다.");
    stage = "production";
    return;
  }
  if (scenes.length + doc().clips.length > 20) throw new Error("클립은 최대 20개입니다.");
  const known = allScenes.map(sceneClipSeconds);
  const unspecified = known.filter(seconds => seconds === undefined).length;
  const remainder = target / fps - known.reduce((sum, seconds) => sum + (seconds ?? 0), 0);
  const share = unspecified ? Math.floor(remainder / unspecified) : 0;
  let position = 0;
  for (const [index, scene] of allScenes.entries()) {
    const seconds = known[index] ?? Math.max(4, Math.min(15,
      share + Number(position++ < remainder % unspecified)));
    if (!scenes.includes(scene)) continue;
    doc().clips.push(newClip(scene, seconds));
  }
  await save();
  stage = "production";
}

function story() {
  const storyboard = storyView === "storyboard";
  const board = storyboard ? currentStoryboard() : null;
  const root = panel(storyboard ? "콘티" : "시나리오",
    storyboard ? "장면별 콘티로 구도와 연출을 미리 확인할 수 있습니다."
      : "기획안을 장면으로 구성하고 행동·대사를 편집합니다.");

  const showRequest = el("button", "Payload · Response 보기");
  showRequest.type = "button";
  showRequest.addEventListener("click", () => $("story-payload").focus());

  if (!storyboard) {
    const requirements = field("공통 요청사항 (선택)", doc().scenarioRequirements,
      value => { doc().scenarioRequirements = value; }, {multiline: true, full: true, limit: 600});
    requirements.querySelector("textarea").placeholder = "예: 인물 간 자연스러운 대화 포함, 주요 장면에 한두 줄씩";
    root.append(requirements);
  }

  const controls = storyboard ? [
    button("시나리오로 돌아가기", () => { storyView = "scenario"; }),
    button(board ? "이미지 콘티 다시 생성" : "이미지 콘티 생성", generateStoryboardImage,
      {primary: true, disabled: !doc().scenes.length}),
    button("전체 장면을 클립에 추가", addAllScenesToProduction, {disabled: !doc().scenes.some(scene => scene.prompt.trim())}),
  ] : [
    button("시나리오 생성", generateScenario, {primary: !doc().scenes.length}),
    button("장면 추가", async () => {
      doc().scenes.push({title: "새 장면", prompt: "", direction: ""});
      await save();
    }, {disabled: doc().scenes.length >= 40}),
    button("콘티로 이동", () => {
      if (!doc().scenes.some(scene => scene.title.trim() && scene.prompt.trim())) {
        throw new Error("콘티로 이동하려면 제목과 본문이 있는 장면이 필요합니다.");
      }
      storyView = "storyboard";
    }, {primary: true, disabled: !doc().scenes.length}),
  ];
  root.append(actions(...controls, showRequest));
  if (board) {
    root.append(storyboardImage(storyboardPath(board.id, "sheet"), "전체 장면 이미지 콘티", "storyboard-sheet"));
  } else if (storyboard && doc().storyboard) {
    root.append(el("small", storyboardLookChanged(doc().storyboard) ? staleStoryboardMessage
      : "장면, 화면 비율 또는 공용 에셋이 바뀌었습니다. 이미지 콘티를 다시 생성하세요."));
  }
  screen.append(root);

  doc().scenes.forEach((scene, index) => {
    const card = el("article", undefined, "card");
    const title = "장면 " + (index + 1);
    if (storyboard) {
      const context = el("details");
      context.append(el("summary", "장면 본문"), el("p", scene.prompt, "storyboard-context"));
      card.append(el("h3", title + " · " + scene.title));
      if (sceneClipSeconds(scene)) card.append(el("small", "씬 길이 " + scene.durationSeconds + "초"));
      const frame = storyboardFrame(scene, board);
      if (frame) {
        card.append(storyboardImage(storyboardPath(frame.boardId, "frames/" + frame.index),
          title + " 시작 구도", "storyboard-frame"));
      }
      card.append(context, actions(button("클립에 추가", async () => {
        if (!scene.prompt.trim()) throw new Error("장면 본문을 먼저 입력하세요.");
        if (sceneAlreadyAdded(scene)) return;
        doc().clips.push(newClip(scene));
        await save();
        notice("장면을 제작 클립에 추가했습니다.");
      }, {disabled: !scene.prompt.trim() || sceneAlreadyAdded(scene) || doc().clips.length >= 20})));
    } else {
      const cast = doc().plan?.characters ?? [];
      const sceneCast = scene.characterIds?.map(id => cast.find(actor => actor.id === id)?.name ?? id);
      card.append(el("h3", title));
      if (sceneCast) card.append(el("small", sceneCast.length ? "출연 · " + sceneCast.join(", ") : "출연 없음"));
      if (scene.openingState) card.append(el("small", "시작 상태 · " + scene.openingState));
      if (scene.endingState) card.append(el("small", "종료 상태 · " + scene.endingState));
      card.append(field("제목", scene.title, value => { scene.title = value; }, {limit: 120}),
        field("씬 길이 (초)", sceneClipSeconds(scene), value => {
          if (value === undefined) delete scene.durationSeconds;
          else scene.durationSeconds = value;
        }, {number: true, min: 4, max: 15, optional: true}),
        field("행동·대사", scene.prompt, value => { scene.prompt = value; },
          {multiline: true, full: true, limit: 8000}),
        actions(button("장면 삭제", async () => {
          doc().scenes.splice(index, 1);
          await save();
        })));
    }
    screen.append(card);
  });
  screen.append(storyRequestPanel());
  showStoryRequest();
}

function videoSettings(clip) {
  const query = new URLSearchParams({duration: clip.duration});
  if (doc().model) {
    const separator = doc().model.indexOf("/");
    query.set("provider", doc().model.slice(0, separator));
    query.set("model", doc().model.slice(separator + 1));
  }
  return request("video/config?" + query);
}
async function checkAssets() {
  const assets = await request("movies/assets/resolve", {ids: doc().assets.map(asset => asset.id)});
  if (assets.some((asset, index) => asset.sha256 !== doc().assets[index].sha256)) {
    throw new Error("공용 에셋 파일이 변경되었습니다. 기획에서 에셋을 다시 확정하세요.");
  }
  return assets.map(asset => asset.id);
}
function clipMessage(clip, previous) {
  return [
    "이 클립의 승인된 행동·대사·카메라를 따릅니다. 대사 원문과 화자를 유지하고 지정되지 않은 발화를 추가하지 않습니다. 배경음악은 사용하지 않습니다.",
    clip.inState && "시작 상태: " + clip.inState.trim(),
    previous?.observedOut?.trim() && "이전 클립에서 검수한 종료 상태: " + previous.observedOut.trim(),
    clip.outState && "이 클립의 종료 상태: " + clip.outState.trim()
  ].filter(Boolean).join("\n");
}
async function preparePrevis(clip, {replace, correction = "", assets: sharedAssets} = {}) {
  if (activeAttempt(clip)) throw new Error("이 클립의 제작이 진행 중입니다.");
  if (!clip.title.trim() || !clip.prompt.trim()) throw new Error("클립 제목과 행동·대사를 입력하세요.");
  if (!Number.isInteger(clip.duration) || clip.duration < 4 || clip.duration > 15) {
    throw new Error("생성 길이는 4~15초 사이의 정수여야 합니다.");
  }
  const settings = await videoSettings(clip);
  if (!settings.configured || clip.duration < settings.minDuration || clip.duration > settings.maxDuration) {
    throw new Error("영상 모델의 인증 및 지원 길이를 확인하세요.");
  }
  const assets = sharedAssets ?? await checkAssets();
  const attempt = {state: "previs-submitting", planVersion: clip.planVersion, previsStart: "planned"};
  if (correction) attempt.previsCorrection = correction;
  const message = clipMessage(clip);
  const cast = doc().planStatus === "confirmed" ? doc().plan?.characters ?? [] : [];
  const clipCast = clip.characterIds ? cast.filter(actor => clip.characterIds.includes(actor.id)) : cast;
  attempt.previsRequest = {
    ...usageSettings(), sessionId: uuid(), duration: clip.duration, aspect: doc().aspect, assets,
    message: correction ? message + "\n프리비즈 보정 요청: " + correction : message, scenarioTitle: clip.title,
    scenarioScenes: [{title: clip.title, prompt: clip.prompt, direction: clip.direction, durationSeconds: clip.duration}],
    ...(clipCast.length ? {
      previsCast: clipCast.map(({id, name, role, assetId}) => ({id, name, role, assetId}))
    } : {}),
    timingMode: "event", moviePrevisStart: "planned"
  };
  const superseded = replace?.previsId ? clip.attempts.filter(item => item.previsId === replace.previsId && !item.superseded) : [];
  for (const item of superseded) item.superseded = true;
  clip.attempts.push(attempt);
  const slot = [...screen.querySelectorAll(".clip-results[data-clip-id]")].find(node => node.dataset.clipId === clip.id);
  if (slot) refreshClipResults(slot, clip);
  try {
    await save();
  } catch (error) {
    clip.attempts = clip.attempts.filter(item => item !== attempt);
    for (const item of superseded) delete item.superseded;
    throw error;
  }
  await submitPrevis(clip, attempt);
}

async function submitPrevis(clip, attempt) {
  try {
    const integration = await request("previs/generate", attempt.previsRequest, "POST", undefined, {clipId: clip.id});
    attempt.previsId = integration.jobId;
    const mediaIndex = integration.media?.findIndex(item => item.mediaType === "video/mp4");
    if (mediaIndex >= 0) {
      attempt.mediaIndex = mediaIndex;
      attempt.state = "ready";
    } else {
      attempt.state = "previs";
    }
    delete attempt.previsRequest;
  } catch (error) {
    attempt.message = error.message;
    if (error.status >= 400 && error.status < 500 && ![408, 409, 429].includes(error.status)) {
      attempt.state = "failed";
      delete attempt.previsRequest;
    }
    await save();
    throw error;
  }
  await save();
}
async function submitVideo(clip, source) {
  if (source.superseded || source.planVersion !== clip.planVersion || !canSubmitFromPrevis(clip, source)) {
    throw new Error("클립 계획 또는 이전 채택 결과가 바뀌었습니다. 프리비즈를 다시 준비하세요.");
  }
  let attempt = source;
  if (source.state !== "submitting") {
    if (!videoRequestAvailable()) throw new Error("진행 중인 영상 생성이 끝난 뒤 다음 클립을 제출하세요.");
    const settings = await videoSettings(clip);
    if (doc().model && settings.provider + "/" + settings.model !== doc().model) {
      throw new Error("선택한 영상 모델을 사용할 수 없습니다.");
    }
    if (!settings.configured || clip.duration < settings.minDuration || clip.duration > settings.maxDuration) {
      throw new Error("영상 모델의 인증 및 지원 길이를 확인하세요.");
    }
    const body = {
      ...usageSettings(), requestId: uuid(), source: {jobId: source.previsId, mediaIndex: source.mediaIndex},
      prompt: clipMessage(clip, clip.transition === "continuous" ? previousClip(clip) : null),
      duration: clip.duration, resolution: settings.resolutions[0], region: settings.region,
      provider: settings.provider, model: settings.model, assets: await checkAssets(),
      referenceMode: settings.defaultReferenceMode ?? "video",
      characterMotion: "independent", aspect: doc().aspect,
      voiceEnabled: true, musicEnabled: false
    };
    const previous = clip.transition === "continuous" ? previousClip(clip) : null;
    const boundary = previous && (source.previsStart === "planned" || source.previousPrevisId) ? {
      previousVideo: accepted(previous).videoId,
      previousEnd: previous.inFrame + previous.frames,
      previousState: previous.observedOut?.trim() ?? "",
    } : {};
    if (source.state === "ready") {
      Object.assign(attempt, boundary, {state: "submitting", submission: body});
    } else {
      attempt = {state: "submitting", submission: body, previsId: source.previsId, mediaIndex: source.mediaIndex,
        planVersion: source.planVersion, previousVideo: source.previousVideo, previousEnd: source.previousEnd,
        previousState: source.previousState, previousPrevisId: source.previousPrevisId, previsStart: source.previsStart,
        previsStatus: source.previsStatus, ...boundary};
      clip.attempts.push(attempt);
    }
    await save();
  }
  try {
    const job = await request("video/generate", attempt.submission, "POST", undefined, {clipId: clip.id});
    attempt.videoId = job.id;
    attempt.state = job.state;
    attempt.message = job.message;
    delete attempt.submission;
  } catch (error) {
    attempt.message = error.message;
    if (error.status >= 400 && error.status < 500 && error.status !== 408 && error.status !== 429) {
      attempt.state = "failed";
      delete attempt.submission;
    }
    await save();
    throw error;
  }
  await save();
}

function attemptView(clip, attempt, index, previews) {
  const item = el("div", undefined, "attempt");
  const status = jobStates[attempt.state] || attempt.state;
  item.append(el("strong", "시도 " + (index + 1) + " · " + status +
    (attempt.superseded ? " · 프리비즈 교체 요청됨" : "") +
    (attempt.videoId && attempt.videoId === clip.selected && editingClips().includes(clip) ? " · 채택됨" : "")));
  if (attempt.previsCorrection) item.append(el("small", "프리비즈 보정 요청 · " + attempt.previsCorrection));
  if (attempt.actualModel) item.append(el("small", "실행 모델 " + attempt.actualModel));
  if (attempt.previsStatus === "incomplete") item.append(el("small", "프리비즈에 미해결 연출이 있습니다. 영상을 제출하기 전에 프리비즈를 검토하세요."));
  if (attempt.message) item.append(el("small", attempt.message));
  if (attempt !== previews.previs && attempt.previsId && Number.isInteger(attempt.mediaIndex)) {
    const url = endpoint("jobs/" + attempt.previsId + "/media/" + attempt.mediaIndex);
    item.append(clipPreview("프리비즈 결과", url, false));
  }
  if (attempt !== previews.video && attempt.videoId && attempt.state === "completed") {
    const url = endpoint("video/jobs/" + attempt.videoId + "/video");
    item.append(clipPreview("생성 영상 결과", url, false));
  }
  const controls = actions();
  controls.dataset.attemptIndex = index;
  item.append(controls);
  refreshAttemptActions(controls, clip, attempt, previews);
  return item;
}

function refreshAttemptActions(controls, clip, attempt, previews) {
  const ready = attempt.state === "ready" && !attempt.superseded;
  const retry = !attempt.superseded && stopped.has(attempt.state) && Number.isInteger(attempt.mediaIndex) &&
    attempt.mediaIndex >= 0 && attempt.planVersion === clip.planVersion && !activeAttempt(clip) && !readyAttempt(clip);
  const adopt = attempt !== previews.video && attempt.videoId && attempt.state === "completed";
  const key = JSON.stringify([attempt.state, ready, retry, adopt && attempt.videoId, clip.selected,
    adopt && canAdoptVideo(clip, attempt)]);
  if (controls.dataset.actionsKey !== key) {
    const tools = [];
    if (attempt.state === "previs-submitting") {
      tools.push(button("같은 세션으로 프리비즈 접수 재확인", () => submitPrevis(clip, attempt)));
    }
    if (attempt.state === "submitting") tools.push(button("같은 요청 ID로 접수 재확인", () => submitVideo(clip, attempt)));
    if (ready || retry) {
      const generate = button(ready ? "영상 생성" : "같은 프리비즈로 새 영상",
        () => submitVideo(clip, attempt), {primary: ready});
      generate.dataset.generateVideo = "";
      tools.push(generate);
    }
    if (adopt) tools.push(adoptVideoButton(clip, attempt));
    controls.replaceChildren(...tools);
    controls.hidden = !tools.length;
    controls.dataset.actionsKey = key;
  }
  const generate = controls.querySelector("[data-generate-video]");
  if (generate) {
    generate.disabled = !videoRequestAvailable() || Boolean(activeAttempt(clip)) ||
      attempt.planVersion !== clip.planVersion || !canSubmitFromPrevis(clip, attempt);
  }
}

function refreshProductionAttempts() {
  const clipsById = new Map(doc().clips.map(clip => [clip.id, clip]));
  for (const slot of screen.querySelectorAll(".clip-results[data-clip-id]")) {
    const clip = clipsById.get(slot.dataset.clipId);
    if (!clip) continue;
    const previews = latestClipResults(clip);
    refreshClipResults(slot, clip, previews);
    for (const controls of slot.parentElement.querySelectorAll(":scope > .attempt > [data-attempt-index]")) {
      const attempt = clip.attempts[Number(controls.dataset.attemptIndex)];
      if (attempt) refreshAttemptActions(controls, clip, attempt, previews);
    }
  }
}

function previousPrevis(clip) {
  const previous = previousClip(clip);
  if (!previous) return null;
  const chosen = accepted(previous);
  const candidates = previous.attempts.filter(attempt => !attempt.superseded && attempt.planVersion === previous.planVersion &&
    attempt.previsId && Number.isInteger(attempt.mediaIndex) && attempt.mediaIndex >= 0);
  return candidates.find(attempt => attempt.previsId === chosen?.previsId) ?? candidates.at(-1);
}

function canSubmitFromPrevis(clip, attempt) {
  if (attempt.previsStart === "planned" && !attempt.videoId && attempt.state !== "submitting") {
    const previous = previousClip(clip);
    return clip.transition !== "continuous" || Boolean(previous && accepted(previous));
  }
  if (!attempt.previousPrevisId || attempt.videoId || attempt.state === "submitting") return matchingBoundary(clip, attempt);
  if (previousPrevis(clip)?.previsId !== attempt.previousPrevisId) return false;
  if (clip.transition !== "continuous") return true;
  const previous = previousClip(clip);
  return Boolean(previous && accepted(previous)?.previsId === attempt.previousPrevisId);
}

function hasCurrentPrevis(clip) {
  return clip.attempts.some(attempt => !attempt.superseded && attempt.planVersion === clip.planVersion &&
    attempt.previsId && Number.isInteger(attempt.mediaIndex) && attempt.mediaIndex >= 0);
}

function previsBatchClips() {
  const sceneOrder = new Map(doc().scenes.map((scene, index) =>
    [sceneClipKey(scene, index, doc().scenarioJobId), index]));
  return editingClips().sort((left, right) => (sceneOrder.get(sceneClipKey(left)) ?? Infinity) -
    (sceneOrder.get(sceneClipKey(right)) ?? Infinity));
}

function readyVideoInBatch(clip) {
  if (clip.excludedFromEdit || activeAttempt(clip)) return null;
  const last = clip.attempts.at(-1);
  const rejectedOpening = last?.state === "failed" && !last.videoId && !last.superseded &&
    last.planVersion === clip.planVersion && last.previsId && Number.isInteger(last.mediaIndex) &&
    last.message === staleStoryboardMessage;
  const attempt = readyAttempt(clip) ?? (rejectedOpening ? last : null);
  return attempt && canSubmitFromPrevis(clip, attempt) ? attempt : null;
}

function nextVideoEntries() {
  return uniqueBatchEntries(doc().clips.map(clip => ({clip, attempt: readyVideoInBatch(clip)})).filter(({attempt}) => attempt),
    clip => ["adopted", "completed", "active", "queued", "submitting"].includes(clipStageStatus(clip, "video")));
}

function uniqueBatchEntries(entries, hasExistingJob) {
  const seen = new Set(doc().clips.filter(clip => !clip.excludedFromEdit && hasExistingJob(clip)).map(clip => sceneClipKey(clip)));
  return entries.filter(({clip}) => {
    const key = sceneClipKey(clip);
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

async function requestAllPrevis() {
  const clips = pendingPrevisClips();
  if (!clips.length) return;
  const assets = await checkAssets();
  const results = await Promise.allSettled(clips.map(clip => preparePrevis(clip, {assets})));
  const errors = results.flatMap((result, index) => result.status === "rejected" ?
    [clips[index].title + " · " + result.reason.message] : []);
  notice(["프리비즈 " + (clips.length - errors.length) + "건 접수", ...errors].join(" / "), errors.length > 0);
}

function pendingPrevisClips() {
  return previsBatchClips().filter(clip => !activeAttempt(clip) && !hasCurrentPrevis(clip));
}

function refreshPrevisBatchButton() {
  const button = $("movie-start-previs-batch");
  if (button) button.disabled = !pendingPrevisClips().length;
}

const clipStatusLabels = {
  adopted: "채택", completed: "완료", incomplete: "검토 필요", active: "생성 중", queued: "대기",
  submitting: "접수 중", ready: "제출 가능", waitingForPrevious: "앞 영상 채택 대기",
  staleBoundary: "프리비즈 갱신 필요", failed: "실패", expired: "만료", cancelled: "취소", empty: "미생성",
};
const clipStatusOrder = Object.keys(clipStatusLabels);

function clipStageStatus(clip, stage) {
  if (stage === "video" && accepted(clip)) return "adopted";
  const attempts = clip.attempts.filter(attempt => !attempt.superseded && attempt.planVersion === clip.planVersion);
  if (stage === "video" && attempts.some(attempt => attempt.videoId && attempt.state === "completed")) return "completed";
  if (stage === "previs" && attempts.some(attempt => Number.isInteger(attempt.mediaIndex) && attempt.mediaIndex >= 0)) {
    return attempts.some(attempt => Number.isInteger(attempt.mediaIndex) && attempt.mediaIndex >= 0 &&
      attempt.previsStatus !== "incomplete") ? "completed" : "incomplete";
  }
  const attempt = attempts.findLast(item => stage === "previs" || item.videoId || item.state === "submitting" ||
    (item.state === "failed" && item.previsId && Number.isInteger(item.mediaIndex) && item.mediaIndex >= 0));
  if (stage === "video" && readyVideoInBatch(clip)) return "ready";
  if (!attempt) {
    if (stage === "video") {
      const previous = previousClip(clip);
      if (clip.transition === "continuous" && (!previous || !accepted(previous))) return "waitingForPrevious";
      const ready = readyAttempt(clip);
      if (ready && !canSubmitFromPrevis(clip, ready)) return "staleBoundary";
    }
    return "empty";
  }
  if (stage === "previs" && attempt.state === "previs") {
    return previsProgress.get(attempt.previsId)?.state === "queued" ? "queued" : "active";
  }
  if (["previs-submitting", "submitting"].includes(attempt.state)) return "submitting";
  if (["running", "preparing"].includes(attempt.state)) return "active";
  if (["queued", "submitted"].includes(attempt.state)) return "queued";
  return Object.hasOwn(clipStatusLabels, attempt.state) ? attempt.state : "empty";
}

function productionClipGroups(clips) {
  const groups = new Map();
  for (const clip of clips) {
    const key = sceneClipKey(clip);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(clip);
  }
  return [...groups.values()];
}

function primaryProductionClip(clips) {
  const included = clips.filter(clip => clip.excludedFromEdit !== true);
  const videoRank = ["adopted", "completed", "active", "queued", "submitting", "ready"];
  for (const status of videoRank) {
    const match = included.find(clip => clipStageStatus(clip, "video") === status);
    if (match) return match;
  }
  return included.find(clip => readyAttempt(clip)) ?? included[0] ?? clips[0];
}

function productionStatusRows() {
  const rows = new Map(doc().scenes.map((scene, index) => [
    sceneClipKey(scene, index, doc().scenarioJobId), {title: `${index + 1}. ${scene.title}`, clips: []},
  ]));
  for (const clip of doc().clips.filter(clip => clip.excludedFromEdit !== true)) {
    const key = sceneClipKey(clip);
    if (!rows.has(key)) rows.set(key, {title: clip.title, clips: []});
    rows.get(key).clips.push(clip);
  }
  return [...rows.values()].map(row => {
    const status = kind => {
      const values = new Set(row.clips.map(clip => clipStageStatus(clip, kind)));
      return clipStatusOrder.find(value => values.has(value)) ?? "empty";
    };
    return {title: row.title, clip: primaryProductionClip(row.clips),
      previs: status("previs"), video: status("video")};
  });
}

function refreshProductionStatus(table) {
  const body = table.tBodies[0];
  for (const [index, row] of productionStatusRows().entries()) {
    let line = body.rows[index];
    if (!line) {
      line = body.insertRow();
      const name = el("th");
      name.scope = "row";
      const link = row.clip ? el("a", row.title) : null;
      if (link) {
        link.addEventListener("click", event => {
          event.preventDefault();
          const cardId = link.hash.slice(1);
          if (!$(cardId)) {
            for (const details of screen.querySelectorAll("details.clip-alternatives")) {
              if (!details.open && details.dataset.clipIds.split(" ").includes(cardId)) {
                details.open = true;
                details.addEventListener("toggle", () => $(cardId)?.focus(), {once: true});
                break;
              }
            }
          }
          $(cardId)?.focus();
        });
      }
      name.append(link ?? row.title);
      line.append(name);
      line.insertCell().append(el("span", "", "clip-status"));
      line.insertCell().append(el("span", "", "clip-status"));
    }
    const link = line.cells[0].querySelector("a");
    if (link && row.clip) link.href = "#movie-clip-" + row.clip.id;
    for (const [column, kind] of [[1, "previs"], [2, "video"]]) {
      const badge = line.cells[column].firstElementChild;
      if (badge.dataset.state !== row[kind]) {
        badge.dataset.state = row[kind];
        badge.textContent = clipStatusLabels[row[kind]];
      }
    }
  }
}

function productionStatusTable() {
  const table = el("table", undefined, "production-status");
  table.id = "production-status";
  table.setAttribute("aria-label", "장면별 제작 현황");
  const header = table.createTHead().insertRow();
  for (const label of ["장면", "프리비즈", "영상"]) {
    const cell = el("th", label);
    cell.scope = "col";
    header.append(cell);
  }
  table.createTBody();
  refreshProductionStatus(table);
  return table;
}

function refreshNextVideoRequest() {
  const control = $("movie-next-video");
  if (!control) return;
  const [next] = nextVideoEntries();
  const hasCapacity = videoRequestAvailable();
  control.disabled = !hasCapacity || !next;
  control.textContent = hasCapacity ? (next ? "다음 영상 요청 · " + next.clip.title : "다음 영상 요청") : "영상 처리 중 · 순서 대기";
}

function production() {
  const root = panel("클립 제작", "준비된 클립의 프리비즈를 한꺼번에 요청합니다. 각 클립의 계획된 시작 상태와 콘티 시작 구도를 참고합니다.");
  const included = doc().clips.filter(clip => !clip.excludedFromEdit);
  const groups = productionClipGroups(doc().clips);
  const startPrevis = button("프리비즈 일괄 생성", requestAllPrevis);
  startPrevis.id = "movie-start-previs-batch";
  const nextVideo = button("다음 영상 요청", async () => {
    const [next] = nextVideoEntries();
    if (!next || !videoRequestAvailable()) return;
    await submitVideo(next.clip, next.attempt);
    notice("영상 1건 접수");
  });
  nextVideo.id = "movie-next-video";
  const bulkAdopt = button("완료 영상 일괄 채택", adoptCompletedVideos,
    {disabled: !doc().clips.some(videoForBulkAdoption)});
  bulkAdopt.id = "movie-bulk-adopt";
  root.append(actions(
    startPrevis,
    nextVideo,
    bulkAdopt));
  if (doc().scenes.length || included.length) root.append(productionStatusTable());
  if (!doc().clips.length) root.append(el("small", "시나리오와 콘티에서 클립을 먼저 추가하세요."));
  screen.append(root);
  refreshPrevisBatchButton();
  refreshNextVideoRequest();
  for (const [index, clips] of groups.entries()) {
    const primary = primaryProductionClip(clips);
    const card = productionClipCard(primary, (index + 1) + ". " + primary.title);
    const alternatives = clips.filter(clip => clip !== primary);
    if (alternatives.length) {
      const details = el("details", undefined, "clip-alternatives");
      details.dataset.clipIds = alternatives.map(clip => "movie-clip-" + clip.id).join(" ");
      const list = el("div", undefined, "stack");
      details.append(el("summary", "같은 장면의 다른 클립 " + alternatives.length + "개"), list);
      details.addEventListener("toggle", () => {
        if (!details.open || list.childElementCount) return;
        alternatives.forEach((clip, alternativeIndex) => list.append(productionClipCard(clip, "대안 클립 " + (alternativeIndex + 1))));
      });
      card.append(details);
    }
    screen.append(card);
  }
}

function productionClipCard(clip, title) {
    const card = el("article", undefined, "card");
    card.id = "movie-clip-" + clip.id;
    card.tabIndex = -1;
    const heading = el("div", undefined, "card-heading");
    heading.append(el("h3", title));
    if (!clip.attempts.length) heading.append(button("프리비즈 생성", () => preparePrevis(clip), {primary: true}));
    card.append(heading);
    const previews = latestClipResults(clip);
    const resultSlot = el("div", undefined, "clip-results");
    resultSlot.dataset.clipId = clip.id;
    const mediaGrid = el("div", undefined, "clip-results-media");
    const previsPane = el("div");
    previsPane.append(el("div"), el("small", "오른쪽 영상은 이전 프리비즈로 생성한 결과입니다."), previsRetryControl(clip));
    mediaGrid.append(previsPane, el("div"));
    resultSlot.append(el("small"), previsProgressView(), mediaGrid);
    refreshClipResults(resultSlot, clip, previews);
    card.append(resultSlot);
    if (clip.storyboardFrame) {
      const frame = clip.storyboardFrame;
      const preview = el("button", "콘티 시작 구도 보기");
      preview.type = "button";
      preview.addEventListener("click", () => showStoryboardPreview(frame, clip.title));
      card.append(preview);
    }
    const fields = el("div", undefined, "fields");
    fields.append(field("제목", clip.title, value => changeClip(clip, "title", value), {limit: 120}),
      field("요청 길이 (초)", clip.duration, value => changeClip(clip, "duration", value), {number: true, min: 4, max: 15}),
      field("앞 클립과 연결", clip.transition, value => changeClip(clip, "transition", value), {
        choices: [["cut", "컷 전환 · 이전 줄거리 참고"], ["continuous", "동작 연속 · 이전 영상 검수 상태 사용"]]
      }));
    card.append(fields, field("행동·대사", clip.prompt, value => changeClip(clip, "prompt", value), {multiline: true, full: true, limit: 8000}),
      field("카메라·조명", clip.direction, value => changeClip(clip, "direction", value), {multiline: true, full: true}),
      field("계획된 시작 상태", clip.inState, value => changeClip(clip, "inState", value), {full: true, limit: 1000}),
      field("계획된 종료 상태", clip.outState, value => changeClip(clip, "outState", value), {full: true, limit: 1000}),
      field("채택 영상에서 확인한 종료 상태", clip.observedOut ?? "", value => {
        clip.observedOut = value;
        exportResult = null;
      }, {full: true, limit: 1000}));
    clip.attempts.toReversed().forEach((attempt, idx) => {
      card.append(attemptView(clip, attempt, clip.attempts.length - idx - 1, previews));
    });
    return card;
}

function updateEditingTimeline(timeline, clips) {
  let start = 0;
  timeline.replaceChildren(...clips.map(clip => {
    const end = start + clip.frames;
    const block = el("div", formatTime(start) + "–" + formatTime(end) + "초 · " + clip.title +
      (accepted(clip) ? "" : " · 채택 대기"));
    block.style.flexGrow = String(clip.frames);
    start = end;
    return block;
  }));
}

function editing() {
  const clips = editingClips({includeExcluded: true});
  const included = editingClips();
  const root = panel("편집과 출력", "원본에서 사용할 시작점과 종료점을 입력하세요. 설정된 기준으로 출력하면 두 지점 사이만 사용합니다.");
  const timeline = el("div", undefined, "timeline actions");
  timeline.id = "movie-edit-timeline";
  updateEditingTimeline(timeline, included);
  async function renderMovie(options = {}) {
    notice("채택된 원본을 편집하고 MP4를 출력하는 중입니다.");
    exportResult = await request(moviePath() + "/render", {...usageSettings(), ...options});
    notice("영화 출력이 완료되었습니다.");
  }
  const output60 = button("60초 MP4 출력", () => renderMovie({outputDuration: 60}),
    {disabled: !canExport60(included)});
  output60.id = "movie-output-60";
  const output = button("설정된 기준으로 MP4 출력", () => renderMovie(), {primary: true, disabled: !canExport()});
  output.id = "movie-output";
  root.append(timeline, actions(output60, output));
  if (exportResult) {
    const url = endpoint(exportResult.url.replace(/^\/api\//, ""));
    root.append(media(url), actions(anchor("MP4 다운로드", url + "?download=true")));
  }
  screen.append(root);
  clips.forEach((clip, index) => {
    const card = el("article", undefined, "card");
    const acceptedAttempt = accepted(clip);
    const previous = included[included.indexOf(clip) - 1] ?? null;
    const excluded = !included.includes(clip);
    card.append(el("h3", (index + 1) + ". " + clip.title),
      el("small", excluded ? "편집에서 제외됨" : !acceptedAttempt ? "클립 제작에서 결과를 채택하세요."
        : matchingBoundary(clip, acceptedAttempt, previous) ? "채택 완료"
        : matchingBoundary(clip, acceptedAttempt, previous, {allowTrim: true})
          ? "앞 클립의 편집 종료점이 바뀌었습니다. 현재 편집 구간으로 출력할 수 있습니다."
          : "앞 클립의 채택 영상 또는 검수 상태가 바뀌었습니다. 연속 클립을 다시 제작하세요."));
    card.append(actions(button(excluded ? "편집에 포함" : "편집에서 제외", async () => {
      if (excluded) clip.excludedFromEdit = false;
      else {
        for (const item of doc().clips.filter(item => sceneClipKey(item) === sceneClipKey(clip))) item.excludedFromEdit = true;
      }
      exportResult = null;
      await save();
    })));
    const fields = el("div", undefined, "fields");
    const toFrame = seconds => Math.round(seconds * fps);
    const endFrame = () => clip.inFrame + clip.frames;
    fields.append(field("원본 사용 시작 (초)", formatTime(clip.inFrame), value => {
      const start = toFrame(value);
      clip.frames = endFrame() - start;
      clip.inFrame = start;
      exportResult = null;
    }, {number: true, validate: value => toFrame(value) >= endFrame() && "시작점은 종료점보다 앞서야 합니다."}),
    field("원본 사용 종료 (초)", formatTime(endFrame()), value => {
      clip.frames = toFrame(value) - clip.inFrame;
      exportResult = null;
    }, {number: true, validate: value => toFrame(value) <= clip.inFrame && "종료점은 시작점보다 뒤여야 합니다."}));
    function move(offset) {
      const groups = productionClipGroups(doc().clips);
      [groups[index], groups[index + offset]] = [groups[index + offset], groups[index]];
      doc().clips = groups.flat();
      exportResult = null;
      return save();
    }
    card.append(fields, actions(button("앞으로", () => move(-1), {disabled: index === 0}),
      button("뒤로", () => move(1), {disabled: index === clips.length - 1}),
      button("클립 제거", async () => {
        if (!confirm("프로젝트에서 이 클립을 제거할까요? 생성된 영상은 숏폼 기록에 남습니다.")) return;
        doc().clips.splice(doc().clips.indexOf(clip), 1); exportResult = null; await save();
      }, {disabled: Boolean(activeAttempt(clip))})));
    screen.append(card);
  });
}

const historyActions = {
  created: "프로젝트 생성", existing: "기존 프로젝트", plan: "기획 저장", plan_confirmed: "기획 확정",
  scenario: "시나리오 저장", storyboard: "콘티 저장", assets: "에셋 변경", production: "클립 제작 상태 저장",
  editing: "클립 구성·채택·편집 저장", saved: "프로젝트 저장",
};
const historyDate = value => value ? new Date(value).toLocaleString("ko-KR", {timeZone: "Asia/Seoul"}) : "저장 시각 미기록";

async function loadMovieHistory(before) {
  const page = await request(moviePath() + "/history" + (before == null ? "" : "?before=" + before));
  historyPage = before == null ? page : {...page, revisions: [...historyPage.revisions, ...page.revisions]};
}

function movieHistory() {
  const root = panel("히스토리", "프로젝트의 저장 버전과 MP4 출력 기록을 확인할 수 있습니다.");
  root.append(actions(button("새로고침", () => loadMovieHistory())));
  screen.append(root);
  if (!historyPage) return;

  const exports = panel("MP4 출력 기록");
  if (!historyPage.exports.length) exports.append(el("small", "출력된 MP4가 없습니다."));
  for (const item of historyPage.exports) {
    const line = el("div", undefined, "asset-line");
    const description = el("div", Number.isFinite(item.duration) ? formatTime(item.duration * fps) + "초 MP4" : "MP4");
    description.append(el("small", historyDate(item.savedAt) + (item.revision == null ? "" : " · 버전 " + item.revision)));
    const url = endpoint(item.url.replace(/^\/api\//, ""));
    line.append(description, actions(anchor("MP4 열기", url), anchor("다운로드", url + "?download=true")),
      resultPlayback("최종 MP4 재생", url));
    exports.append(line);
  }
  screen.append(exports);

  const revisions = panel("작업 저장 기록");
  for (const row of historyPage.revisions) {
    const line = el("div", undefined, "asset-line");
    const description = el("div", "버전 " + row.revision + " · " + (historyActions[row.action] ?? row.action));
    description.append(el("small", historyDate(row.savedAt) + " · 장면 " + row.sceneCount + "개 · 클립 " + row.clipCount + "개"));
    line.append(description, button("버전 보기", async () => {
      historyRevision = await request(moviePath() + "/history/" + row.revision);
      requestAnimationFrame(() => $("history-version")?.scrollIntoView({block: "start"}));
    }));
    revisions.append(line);
  }
  if (historyPage.nextBefore != null) {
    revisions.append(actions(button("이전 기록 더 보기", () => loadMovieHistory(historyPage.nextBefore))));
  }
  screen.append(revisions);
  if (!historyRevision) return;

  const {document: snapshot, revision} = historyRevision;
  const details = panel("버전 " + revision + " · " + snapshot.title);
  details.id = "history-version";
  if (snapshot.summary) {
    const plan = el("details");
    plan.append(el("summary", "기획"), el("p", snapshot.summary, "storyboard-context"));
    details.append(plan);
  }
  if (snapshot.storyboard?.id) {
    details.append(actions(anchor("저장된 콘티 열기", endpoint(storyboardPath(snapshot.storyboard.id, "sheet")))));
  }
  for (const scene of snapshot.scenes) {
    const section = el("details");
    section.append(el("summary", scene.title), el("p", scene.prompt, "storyboard-context"));
    if (scene.direction) section.append(el("p", scene.direction, "storyboard-context"));
    details.append(section);
  }
  for (const clip of snapshot.clips) {
    const section = el("details");
    section.append(el("summary", clip.title +
      (clip.excludedFromEdit === true ? " · 편집 제외" : Number.isInteger(clip.frames) ? " · " + formatTime(clip.frames) + "초" : "")));
    for (const [index, attempt] of (clip.attempts ?? []).entries()) {
      const playback = [];
      const tools = actions(el("small", "시도 " + (index + 1) + " · " + (jobStates[attempt.state] ?? attempt.state)
        + (attempt.videoId && attempt.videoId === clip.selected ? " · 채택" : "")));
      if (attempt.previsId && Number.isInteger(attempt.mediaIndex) && attempt.mediaIndex >= 0) {
        const url = endpoint("jobs/" + attempt.previsId + "/media/" + attempt.mediaIndex);
        tools.append(anchor("프리비즈 열기", url));
        playback.push(resultPlayback("프리비즈 재생", url));
      }
      if (attempt.videoId && attempt.state === "completed") {
        const url = endpoint("video/jobs/" + attempt.videoId + "/video");
        tools.append(anchor("영상 열기", url));
        playback.push(resultPlayback("생성 영상 재생", url));
      }
      section.append(tools, ...playback);
    }
    details.append(section);
  }
  screen.insertBefore(details, exports);
}

const workflowStages = {plan: "기획", scenario: "시나리오", storyboard: "이미지 콘티",
  previs: "프리비즈", video: "영상 생성", export: "최종 MP4 출력"};
const workflowPending = new Set(["submitted", "queued", "preparing", "running"]);

async function loadMovieJobs(before, timeout) {
  const page = await request(moviePath() + "/jobs" + (before == null ? "" : "?before=" + before),
    undefined, "GET", undefined, undefined, timeout);
  jobsPage = before == null ? page : {...page, loadedOlder: true, jobs: [...jobsPage.jobs, ...page.jobs]};
}

function movieJobs() {
  const root = panel("작업 관리");
  const id = el("p", undefined, "job-id");
  id.append(el("span", "프로젝트 Job ID "), el("code", project.jobId ?? project.id));
  root.append(id, el("small", "현재 저장 버전 " + project.revision),
    actions(button("작업 상태 새로고침", () => loadMovieJobs()),
      button("편집·저장 기록 보기", async () => { stage = "history"; await loadMovieHistory(); })));
  screen.append(root);
  if (!jobsPage) return;
  if (!jobsPage.jobs.length) root.append(el("p", "기록된 생성 작업이 없습니다."));
  for (const job of jobsPage.jobs) {
    const card = el("article", undefined, "card");
    const title = [workflowStages[job.stage], job.clipTitle].filter(Boolean).join(" · ");
    const state = job.state === "running" && job.stage !== "video" ? "진행 중"
      : jobStates[job.state] ?? job.state ?? "상태 미확인";
    card.append(el("h3", title), el("small", [state, job.httpStatus && "HTTP " + job.httpStatus,
      job.updatedAt && historyDate(job.updatedAt)].filter(Boolean).join(" · ")));
    if (job.operationId) card.append(el("p", "요청 ID " + job.operationId, "job-id"));
    if (job.childJobId) card.append(el("p", "단계 작업 ID " + job.childJobId, "job-id"));
    if (job.stage === "previs" && job.childJobId && (workflowPending.has(job.state) || previsProgress.has(job.childJobId))) {
      const view = previsProgressView();
      refreshPrevisProgress(view, job.childJobId);
      card.append(view);
    }
    if (job.childJobId && job.state === "completed") {
      const id = encodeURIComponent(job.childJobId);
      const links = {
        storyboard: ["콘티 열기", storyboardPath(id, "sheet")],
        previs: ["프리비즈 열기", "jobs/" + id + "/media/" + job.mediaIndex, "프리비즈 재생"],
        video: ["영상 열기", "video/jobs/" + id + "/video", "생성 영상 재생"],
        export: ["최종 MP4 열기", moviePath() + "/exports/" + id, "최종 MP4 재생"],
      };
      if (links[job.stage] && (job.stage !== "previs" || Number.isInteger(job.mediaIndex) && job.mediaIndex >= 0)) {
        const [label, path, playbackLabel] = links[job.stage];
        const url = endpoint(path);
        if (playbackLabel) card.append(resultPlayback(playbackLabel, url));
        card.append(actions(anchor(label, url)));
      }
    }
    screen.append(card);
  }
  if (jobsPage.nextBefore != null) {
    screen.append(actions(button("이전 작업 더 보기", () => loadMovieJobs(jobsPage.nextBefore))));
  }
}

function render() {
  needsRender = false;
  const list = remembered();
  if (project) list[project.id] = doc().title;
  $("projects").replaceChildren(new Option("프로젝트 선택", ""),
    ...Object.entries(list).map(([id, title]) => new Option(title, id)));
  $("projects").value = project?.id || "";
  $("delete-project").disabled = !project;
  refreshSummary();
  screen.replaceChildren();
  document.querySelectorAll("[data-stage]").forEach(node => {
    node.disabled = !project;
    if (node.dataset.stage === stage && project) node.setAttribute("aria-current", "step");
    else node.removeAttribute("aria-current");
  });
  if (!project) {
    screen.append(panel("프로젝트를 시작하세요", "기획에서 시작해 장면을 만들고, 생성된 클립을 골라 한 편의 영상으로 출력합니다."));
    return;
  }
  [planning, story, production, editing, movieJobs, movieHistory][stages.indexOf(stage)]();
}

function canRefreshScreen() {
  return !busy && !$("storyboard-preview").open && !screen.contains(document.activeElement) && !screen.querySelector("details[open]")
    && !Array.from(screen.querySelectorAll("video")).some(video => !video.paused && !video.ended);
}

async function poll() {
  if (!project || busy) return;
  if (stage === "jobs" && jobsPage?.jobs.some(job => workflowPending.has(job.state)) && canRefreshScreen() &&
      !jobsPage.loadedOlder) {
    try {
      const previous = JSON.stringify(jobsPage);
      await loadMovieJobs(undefined, 10000);
      if (JSON.stringify(jobsPage) !== previous && canRefreshScreen()) render();
    } catch (error) { if (error.status !== 408) showError(error); }
  }
  const attempts = doc().clips.flatMap(clip => clip.attempts)
    .filter(attempt => !stopped.has(attempt.state) && (attempt.state === "previs" || Boolean(attempt.videoId)));
  if (needsRender && canRefreshScreen()) render();
  const statuses = new Map();
  for (const attempt of attempts) {
    if (attempt.state === "previs" && attempt.previsId) {
      statuses.set("previs:" + attempt.previsId, () => readPrevisProgress(attempt.previsId));
    } else if (attempt.videoId) statuses.set("video:" + attempt.videoId,
      () => request("video/jobs/" + attempt.videoId, undefined, "GET", undefined, undefined, 10000));
  }
  if (stage === "jobs") {
    for (const job of jobsPage?.jobs ?? []) {
      if (job.stage === "previs" && workflowPending.has(job.state) && job.childJobId) {
        statuses.set("previs:" + job.childJobId, () => readPrevisProgress(job.childJobId));
      }
    }
  }
  if (!statuses.size) return;
  const queue = [...statuses];
  const reads = new Map(Array.from({length: Math.min(statusReadLimit, queue.length)}, (_, index) => {
    const [key, read] = queue[(statusReadOffset + index) % queue.length];
    return [key, read()];
  }));
  statusReadOffset = (statusReadOffset + statusReadLimit) % queue.length;
  let changed = false;
  try {
    const progressResults = Promise.allSettled(reads.values());
    const results = await Promise.allSettled(attempts.map(async attempt => {
      const key = attempt.state === "previs" ? "previs:" + attempt.previsId : "video:" + attempt.videoId;
      const job = await reads.get(key);
      if (!job) return;
      const before = JSON.stringify(attempt);
      if (attempt.state === "previs") {
        const event = job.events?.findLast(row => row.type === "complete" || row.type === "error");
        if (job.state === "completed") {
          const entries = event?.value?.media || [];
          const index = entries.findIndex(item => item.mediaType === "video/mp4" || item.videoSource);
          const matches = entries[index];
          attempt.state = matches ? "ready" : "failed";
          attempt.mediaIndex = matches?.videoSource?.mediaIndex ?? matches?.index ?? index;
          attempt.previsStatus = event?.value?.completionStatus;
          attempt.message = matches ? "" : "프리비즈 결과에 사용할 MP4가 없습니다.";
        } else if (stopped.has(job.state)) {
          attempt.state = job.state;
          attempt.message = typeof event?.value === "string" ? event.value : event?.value?.message || "";
        }
      } else {
        attempt.state = job.expired ? "expired" : job.state;
        attempt.message = job.message;
        attempt.actualModel = job.options?.model;
        attempt.metering = (job.ai_usage || []).map(row => ({
          id: row.id, model: row.model, cost: row.cost_usd, credits: row.credits_charged, tokens: row.total_tokens
        }));
      }
      if (before !== JSON.stringify(attempt)) changed = true;
    }));
    if (changed) {
      refreshProductionAttempts();
      await save();
    }
    const progressErrors = await progressResults;
    for (const view of screen.querySelectorAll(".previs-progress[data-previs-job-id]")) {
      if (view.dataset.previsJobId) refreshPrevisProgress(view, view.dataset.previsJobId);
    }
    const productionStatus = $("production-status");
    if (productionStatus) {
      refreshProductionStatus(productionStatus);
      refreshPrevisBatchButton();
      refreshNextVideoRequest();
    }
    const error = [...results, ...progressErrors].find(result => result.status === "rejected" && result.reason?.status !== 408);
    if (error) showError(error.reason);
    if (changed) needsRender = true;
    if (needsRender && canRefreshScreen()) render();
    else if (changed) refreshSummary();
  } catch (error) { showError(error); }
}

async function reconcileRememberedProjects() {
  const ids = Object.keys(remembered()).filter(id => /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(id));
  for (let offset = 0; offset < ids.length; offset += 100) {
    const batch = ids.slice(offset, offset + 100);
    let result;
    try {
      result = await request("movies/existing", {ids: batch}, "POST", undefined, undefined, 6000);
    } catch {
      return;
    }
    if (!Array.isArray(result?.ids)) return;
    const present = new Set(result.ids);
    const list = remembered();
    for (const id of batch) {
      if (!present.has(id)) delete list[id];
    }
    try { localStorage.setItem("movie-creator.projects", JSON.stringify(list)); } catch { return; }
  }
}

const initialId = location.hash.slice(1);
const hadInitialProject = Boolean(remembered()[initialId]);
await reconcileRememberedProjects();
render();
if (initialId && (!hadInitialProject || remembered()[initialId])) {
  await execute(() => load(initialId));
} else if (hadInitialProject) {
  history.replaceState(null, "", location.pathname + location.search);
}
try {
  catalog = (await request("video/config")).models || [];
  if (stage === "planning" && !screen.contains(document.activeElement)) render();
} catch { notice("영상 모델 목록을 불러오지 못했습니다."); }
setInterval(() => {
  if (!pollTask) {
    pollTask = poll().catch(showError).finally(() => { pollTask = null; });
  }
}, 5000);
