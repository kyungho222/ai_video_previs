const byId = id => document.getElementById(id);
const form = byId("design-form");
const start = byId("start");
const render = byId("render");
const traceKind = byId("trace-kind");
const preview = byId("preview");
const api = new URL("./api/previs/design-inspector", location.href);
const jobs = new URL(api.href + "/rendered/");
const traces = {design: {}, render: {}};
let designId;
let ready = false;
const placeholders = {
  "model-input": "설계 입력 준비 중",
  "model-result": "모델 응답 대기 중",
  "python-plan": "Python 실행 계획 대기 중",
  checks: "검증·보정 결과 대기 중",
  logs: "작업 로그 대기 중",
};

function show(id, value, placeholder = "") {
  const node = byId(id);
  const text = value == null ? placeholder : typeof value === "string" ? value : JSON.stringify(value, null, 2);
  if (node.textContent !== text) node.textContent = text;
}

function status(message, error = false) {
  byId("status").dataset.error = String(error);
  show("status", message);
}

function showTrace() {
  const trace = traces[traceKind.value];
  show("payload", trace.payload, "보낸 요청이 없습니다.");
  show("response", trace.response, "받은 응답이 없습니다.");
}
traceKind.addEventListener("change", showTrace);

async function jsonRequest(url, options, kind = "design") {
  const response = await fetch(url, {cache: "no-store", signal: AbortSignal.timeout(20000), ...options});
  const text = await response.text();
  let body;
  try { body = JSON.parse(text); }
  catch { body = text; }
  if (kind) {
    traces[kind].response = {status: response.status, body};
    if (traceKind.value === kind) showTrace();
  }
  if (!response.ok) {
    throw new Error(typeof body?.detail === "string" ? body.detail : "요청 실패 (HTTP " + response.status + ")");
  }
  return body;
}

function showPlanOverview(plan) {
  const overview = byId("plan-overview");
  overview.hidden = !plan;
  if (!plan) {
    overview.replaceChildren();
    return;
  }
  const names = new Map((plan.subjects ?? []).map(row => [row.id, row.label || row.id]));
  const named = id => names.get(id) ?? id;
  const time = seconds => Number.isFinite(seconds) ? Number(seconds.toFixed(2)) : "?";
  const interval = row => time(row.start) + "–" + time(row.end) + "초";
  const categories = [
    ["씬 시작", [
      ...(plan.subjects ?? []).map(row => [row.label || row.id, row.position?.map(time).join(", ")].filter(Boolean).join(" · ")),
      ...(plan.initialOwnership ?? []).map(row => [named(row.owner), named(row.prop), row.hand].filter(Boolean).join(" · ")),
    ]],
    ["동작", (plan.tracks ?? []).map(row =>
      [interval(row), named(row.subject), row.action, named(row.target)].filter(Boolean).join(" · "))],
    ["카메라", (plan.scenes ?? []).map(row =>
      [interval(row), row.camera?.framing, row.camera?.movement, ...(row.camera?.focus ?? []).map(named)]
        .filter(Boolean).join(" · "))],
  ];
  overview.replaceChildren(...categories.map(([title, rows]) => {
    const panel = document.createElement("section");
    const heading = document.createElement("h3");
    heading.textContent = title;
    const list = document.createElement("ul");
    for (const row of rows.length ? rows : ["계획된 항목 없음"]) {
      const item = document.createElement("li");
      item.textContent = row;
      list.append(item);
    }
    panel.append(heading, list);
    return panel;
  }));
}

function showDesignScore(result) {
  const panel = byId("design-score");
  panel.hidden = !["completed", "failed", "expired", "cancelled"].includes(result?.state);
  if (panel.hidden) return;

  const metrics = result.designMetrics ?? {};
  const rows = [
    ["최초 설계 정확도", metrics.initialDesign, "산정 불가"],
    ["설계 참조 정합성", metrics.referenceIntegrity, "산정 불가"],
    ["Python 실행 변환율", metrics.executionConversion, "검증 기록 없음"],
    ["Blender 실측 충족률", metrics.blenderMeasurement, "미측정"],
  ];
  byId("design-score-values").replaceChildren(...rows.map(([label, metric, unavailable]) => {
    const row = document.createElement("div");
    const name = document.createElement("dt");
    name.textContent = label;
    const value = document.createElement("dd");
    value.textContent = metric?.percent == null ? unavailable :
      `${metric.percent}% (${metric.passed}/${metric.total})`;
    row.append(name, value);
    return row;
  }));
  const conflicts = metrics.sourceConflicts?.length ?? 0;
  show("design-score-conflicts", conflicts ? `원문에 없는 동작 ${conflicts}건 별도 기록` : "");
}

function showDesign(result) {
  showDesignScore(result);
  show("model-input", result.designInput, placeholders["model-input"]);
  const raw = result.initialResponse;
  const resolved = result.resolvedResponse;
  show("model-result", raw && resolved && JSON.stringify(raw) !== JSON.stringify(resolved) ?
    {최초응답: raw, 최종채택응답: resolved} : raw ?? resolved, placeholders["model-result"]);
  show("python-plan", result.pythonPlan, placeholders["python-plan"]);
  const plan = result.pythonPlan;
  show("plan-summary", plan ? [
    "객체 " + (plan.subjects?.length ?? 0) + "개",
    "동작 " + (plan.tracks?.length ?? 0) + "개",
    "촬영 구간 " + (plan.scenes?.length ?? 0) + "개",
  ].join(" · ") : "");
  showPlanOverview(plan);
  show("checks", result.checks, placeholders.checks);
  show("logs", result.logs?.length ? result.logs.join("\n") : null, placeholders.logs);
}

async function watch(jobId) {
  show("job-id", "작업 ID " + jobId);
  const path = api.href + "/" + encodeURIComponent(jobId);
  while (true) {
    const result = await jsonRequest(path);
    showDesign(result);
    if (result.state === "completed") {
      designId = jobId;
      ready = Boolean(result.pythonPlan);
      status("설계 확인 완료");
      return;
    }
    if (result.state === "failed" || result.state === "expired" || result.state === "cancelled") {
      status(typeof result.error === "string" ? result.error :
        result.error?.message || "설계 작업이 중단되었습니다.", true);
      return;
    }
    status(result.designInput ? "모델 설계 및 Python 검증 중" : "설계 요청 준비 중");
    await new Promise(resolve => setTimeout(resolve, 2500));
  }
}

async function run(action) {
  start.disabled = true;
  render.disabled = true;
  try { await action(); }
  catch (error) { status(error.message, true); }
  finally {
    start.disabled = false;
    render.disabled = !ready;
  }
}

form.addEventListener("submit", event => {
  event.preventDefault();
  if (start.disabled) return;
  const message = byId("scenario").value.trim();
  if (!message) {
    status("시나리오를 입력하세요.", true);
    byId("scenario").focus();
    return;
  }
  void run(async () => {
    const payload = {message, duration: Number(byId("duration").value), aspect: byId("aspect").value,
      contentFilterEnabled: true, usageLogEnabled: false};
    ready = false;
    designId = undefined;
    preview.hidden = true;
    preview.removeAttribute("src");
    preview.load();
    traces.design = {payload, response: "응답 대기 중"};
    traces.render = {};
    traceKind.value = "design";
    showTrace();
    show("job-id", "");
    show("plan-summary", "");
    showPlanOverview();
    showDesignScore();
    show("render-job-id", "");
    for (const [id, text] of Object.entries(placeholders)) show(id, text);
    status("설계 요청 접수 중");
    const result = await jsonRequest(api, {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload)});
    const currentUrl = new URL(location.href);
    currentUrl.searchParams.delete("render");
    currentUrl.hash = result.jobId;
    history.replaceState(null, "", currentUrl);
    await watch(result.jobId);
  });
});

async function watchRender(jobId) {
  show("render-job-id", "렌더링 작업 ID " + jobId);
  const path = new URL(encodeURIComponent(jobId), jobs);
  while (true) {
    const result = await jsonRequest(path, undefined, "render");
    const terminal = result.events?.findLast(event => event.type === "complete" || event.type === "error");
    if (result.state === "completed") {
      const index = terminal?.value?.media?.findIndex(item => item.mediaType === "video/mp4");
      if (index == null || index < 0) throw new Error("완료된 작업에서 프리비즈 MP4를 찾지 못했습니다.");
      preview.src = new URL(encodeURIComponent(jobId) + "/media/" + index, jobs);
      preview.hidden = false;
      try {
        const evaluationUrl = new URL(api.href + "/" + encodeURIComponent(designId));
        evaluationUrl.searchParams.set("renderJobId", jobId);
        const evaluation = await jsonRequest(evaluationUrl, undefined, null);
        showDesignScore(evaluation);
      } catch (error) {
        console.warn("Blender 측정값 조회 실패", error);
      }
      status(terminal.value.completionStatus === "incomplete" ?
        "MP4 재생 가능 · 연출 검토 필요" : "프리비즈 렌더링 완료");
      return;
    }
    if (result.state === "failed" || result.state === "expired" || result.state === "cancelled") {
      throw new Error(typeof terminal?.value === "string" ? terminal.value :
        terminal?.value?.message || "프리비즈 렌더링이 중단되었습니다.");
    }
    await new Promise(resolve => setTimeout(resolve, 2500));
  }
}

render.addEventListener("click", () => {
  if (!ready || render.disabled) return;
  void run(async () => {
    const path = api.href + "/" + encodeURIComponent(designId) + "/render";
    traces.render = {payload: {method: "POST", path, body: null}, response: "응답 대기 중"};
    traceKind.value = "render";
    showTrace();
    status("확정된 설계로 프리비즈 렌더링 중");
    const result = await jsonRequest(path, {method: "POST"}, "render");
    const currentUrl = new URL(location.href);
    currentUrl.searchParams.set("render", result.jobId);
    history.replaceState(null, "", currentUrl);
    await watchRender(result.jobId);
  });
});

const savedJob = location.hash.slice(1);
const savedRender = new URLSearchParams(location.search).get("render") ?? "";
const jobIdFormat = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i;
if (jobIdFormat.test(savedJob)) {
  void run(async () => {
    await watch(savedJob);
    if (ready && jobIdFormat.test(savedRender)) await watchRender(savedRender);
  });
}
