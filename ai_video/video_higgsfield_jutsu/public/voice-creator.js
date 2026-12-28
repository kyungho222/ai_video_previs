const $ = (id) => document.getElementById(id);
const design = $("design");
const dialogue = $("dialogue");
const labels = { qwen: "Qwen3-TTS", elevenlabs: "ElevenLabs" };
const attributes = {
  range: "음역", timbre: "음색", resonance: "공명", texture: "질감", phonation: "발성",
  pronunciation: "발음", pace: "말하기 속도", intonation: "억양 변화", breathing: "호흡",
  personality: "성격", speakingStyle: "말투", maturity: "성숙도", exclude: "제외 특성",
};
const fields = ["name", "gender", "age", "description", ...Object.keys(attributes)];
let config, library, editingSample = null, offset = 0;
let dialogueChoices = new Map();
let latestRequest = 0;
let historyRevision = 0;
const historyGroups = new Map();
const databaseKey = "voice-creator.database.v1";
const databaseSettings = $("database-settings");

function readDatabaseSettings() {
  return Object.fromEntries(Array.from(databaseSettings.querySelectorAll("input"), (field) => [
    field.name, field.type === "checkbox" ? field.checked : field.value.trim(),
  ]));
}
function databasePayload() {
  const settings = readDatabaseSettings();
  if (!settings.usageLogEnabled) return { usageLogEnabled: false };
  for (const field of databaseSettings.querySelectorAll("input[required]")) {
    field.value = field.value.trim();
    if (!field.validity.valid) {
      $("database-panel").open = true;
      field.reportValidity();
      throw new Error("DB 기록 설정을 확인하세요.");
    }
  }
  return settings;
}
function showDatabaseStatus(status) {
  const labels = {
    queued: "DB 등록 대기열에 저장됨",
    disabled: "DB 기록 꺼짐",
    writes_disabled: "DB 기록을 사용할 수 없음",
    not_metered: "등록할 공급사 사용량 없음",
    queue_error: "DB 기록을 대기열에 저장하지 못함",
  };
  $("voice-db-status").textContent = labels[status] || "";
}
function loadDatabaseSettings(defaults) {
  let stored;
  try { stored = JSON.parse(localStorage.getItem(databaseKey)); } catch { stored = null; }
  for (const field of databaseSettings.querySelectorAll("input")) {
    const value = stored?.[field.name];
    if (field.type === "checkbox") field.checked = typeof value === "boolean" ? value : defaults[field.name];
    else field.value = typeof value === "string" ? value : defaults[field.name];
  }
  $("voice-db-status").textContent = readDatabaseSettings().usageLogEnabled ? "DB 기록 켜짐" : "DB 기록 꺼짐";
}
databaseSettings.addEventListener("change", () => {
  const settings = readDatabaseSettings();
  try { localStorage.setItem(databaseKey, JSON.stringify(settings)); } catch { /* Settings still apply to this request. */ }
  $("voice-db-status").textContent = settings.usageLogEnabled ? "DB 기록 켜짐" : "DB 기록 꺼짐";
});

function node(tag, text = "") {
  const item = document.createElement(tag);
  item.textContent = text;
  return item;
}
function option(value, text) {
  return new Option(text, value);
}
function button(text, action) {
  const item = node("button", text);
  item.type = "button";
  item.className = "secondary";
  item.addEventListener("click", () => run(item, action));
  return item;
}
function notify(text, error = false) {
  $("status").textContent = text;
  $("status").dataset.error = String(error);
}
async function run(trigger, action) {
  if (trigger) trigger.disabled = true;
  try {
    notify("");
    await action();
  } catch (error) {
    notify(error.message, true);
  } finally {
    if (trigger) trigger.disabled = false;
  }
}
async function api(path = "", body, method = body ? "POST" : "GET") {
  const form = body instanceof FormData;
  const url = new URL("./api/voices" + path, location.href);
  const trace = method === "GET" ? null : ++latestRequest;
  let waitTimer;
  if (trace !== null) {
    const payload = form ? Object.fromEntries(Array.from(body, ([key, value]) => [
      key, value instanceof File ? { name: value.name, type: value.type, sizeBytes: value.size } : value,
    ])) : body;
    $("voice-payload").textContent = JSON.stringify({ method, path: url.pathname + url.search, body: payload }, null, 2);
    $("voice-response").textContent = "응답 대기 중…";
    const started = performance.now();
    waitTimer = setInterval(() => {
      if (trace === latestRequest) {
        const seconds = Math.floor((performance.now() - started) / 1000);
        $("voice-response").textContent = "응답 대기 중 · " + seconds + "초 경과";
      }
    }, 1000);
  }
  let response, data;
  try {
    response = await fetch(url, {
      method,
      ...(body === undefined ? {} : {
        body: form ? body : JSON.stringify(body),
        headers: form ? {} : { "Content-Type": "application/json" },
      }),
    });
    const raw = await response.text();
    try {
      data = JSON.parse(raw);
    } catch {
      data = { detail: raw || "응답 본문이 비어 있습니다." };
    }
  } catch (error) {
    if (trace === latestRequest) {
      $("voice-response").textContent = JSON.stringify({ error: error.message }, null, 2);
    }
    throw error;
  } finally {
    if (waitTimer !== undefined) clearInterval(waitTimer);
  }
  if (trace === latestRequest) {
    $("voice-response").textContent = JSON.stringify({ status: response.status, body: data }, null, 2);
  }
  if (!response.ok) {
    const message = typeof data.detail === "string" ? data.detail :
      data.detail?.map((error) => error.loc.slice(1).join(".") + " " + error.msg).join(" · ");
    throw new Error(message || "보이스 요청에 실패했습니다.");
  }
  return data;
}
function profile() {
  const values = Object.fromEntries(new FormData(design));
  return Object.fromEntries(fields.filter((key) => values[key]?.trim()).map((key) =>
    [key, key === "age" ? Number(values[key]) : values[key].trim()]));
}
function loadProfile(values) {
  for (const key of fields) design.elements[key].value = values[key] ?? "";
}
function setChoices(select, items, first) {
  const prior = select.value;
  select.replaceChildren(...(first ? [option("", first)] : []), ...items);
  if (Array.from(select.options).some((item) => item.value === prior)) select.value = prior;
}
for (const [key, label] of Object.entries(attributes)) {
  const field = node("label", label), input = node("input");
  input.name = key;
  input.maxLength = 160;
  field.append(input);
  $("attributes").append(field);
}
const voiceById = (id) => library?.voices.find((voice) => voice.id === id);
function edit(voice) {
  editingSample = voice?.sampleId ?? null;
  $("save-settings").disabled = !editingSample;
  $("voice-active").checked = voice?.active ?? true;
  if (voice) loadProfile(voice.profile);
}
function setBinding() {
  $("default-voice").value = library?.bindings[$("character").value] ?? "";
}
function syncModes() {
  const provider = design.elements.provider.value;
  const fixed = config.designDefaults;
  $("design-accent").value = fixed.accent;
  $("design-duration").value = fixed.targetSeconds;
  $("design-sample").value = provider === "elevenlabs" ? fixed.elevenlabsSample : fixed.sample;
  $("design-sample-note").hidden = provider !== "elevenlabs";
  if (provider !== "qwen") design.elements.mode.value = "design";
  design.elements.mode.options[1].disabled = provider !== "qwen";
  $("preset-speaker").hidden = design.elements.mode.value !== "preset";
  design.elements.seed.disabled = !config.providers.find((item) => item.id === provider)?.seed;
}
function audioLink(id, file) {
  return new URL("./api/voices/samples/" + id + "/audio/" + file, location.href).href;
}
function player(id, file = "representative.wav") {
  const audio = node("audio");
  audio.controls = true;
  audio.preload = "none";
  audio.src = audioLink(id, file);
  return audio;
}
function download(id, file, label) {
  const link = node("a", label);
  link.href = audioLink(id, file) + "?download=true";
  return link;
}
async function saveVoice(sampleId) {
  $("design-panel").open = true;
  if (!design.elements.name.reportValidity()) return;
  const id = $("editor-target").value;
  const saved = await api(id ? "/" + id : "", {sampleId, profile: profile(), active: $("voice-active").checked},
                          id ? "PUT" : "POST");
  await refreshLibrary();
  $("editor-target").value = saved.id;
  edit(saved);
  notify("보이스 버전 " + saved.version + " 저장 완료");
}
function collapsibleCard(heading) {
  const card = node("details");
  card.className = "card";
  card.open = true;
  const summary = node("summary");
  summary.append(heading);
  card.append(summary);
  return card;
}
function sampleCard(sample, grouped = false) {
  const kind = { dialogue: "대사 음원", upload: "업로드 음원", design: "설계 후보", preset: "프리셋 후보" }[sample.kind];
  const card = collapsibleCard(node(grouped ? "h4" : "h3", grouped ? kind : sample.profile?.name || kind));
  card.append(node("small", [sample.model, sample.duration + "초", sample.sampleRate + " Hz"].filter(Boolean).join(" · ")),
              player(sample.id));
  if (sample.transcript) card.append(node("p", sample.transcript));
  if (sample.clippedSamples) card.append(node("small", "원본 클리핑 표본 " + sample.clippedSamples + "개"));
  if (sample.fitsWindow === false) card.append(node("p", "음원이 지정된 발화 구간보다 깁니다."));
  const actions = node("div");
  actions.className = "actions";
  actions.append(download(sample.id, "representative.wav", "WAV"), download(sample.id, sample.original, "원본"));
  for (const variant of sample.derivatives) {
    actions.append(download(sample.id, variant.file, variant.targetSeconds + "초 참조"));
  }
  if (sample.kind !== "dialogue") {
    actions.append(button("대표 음원으로 저장", () => saveVoice(sample.id)));
  } else {
    actions.append(button("영상용 등록", async () => {
      const exported = await api("/samples/" + sample.id + "/video-audio", {});
      const result = node("pre", JSON.stringify(exported.voiceClip || {assetId: exported.asset.id}, null, 2));
      actions.append(result);
    }));
  }
  card.append(actions);
  return card;
}
async function refreshLibrary() {
  library = await api();
  const choices = library.voices.map((voice) => option(voice.id, voice.profile.name + " · v" + voice.version));
  setChoices($("editor-target"), choices, "새 보이스");
  setChoices($("default-voice"), choices.map((choice) => {
    const voice = voiceById(choice.value);
    const item = choice.cloneNode(true);
    item.disabled = !voice.active;
    return item;
  }), "연결 없음");
  setBinding();
  const prior = $("dialogue-voice").value;
  dialogueChoices = new Map(library.voices.filter((voice) => voice.active).map((voice) => [voice.id + ":" + voice.version, voice]));
  setChoices($("dialogue-voice"), Array.from(dialogueChoices, ([key, voice]) =>
    option(key, voice.profile.name + " · v" + voice.version)), "보이스 선택");
  if (dialogueChoices.has(prior)) $("dialogue-voice").value = prior;
  $("library").replaceChildren(...library.voices.map((voice) => {
    const card = collapsibleCard(node("h3", voice.profile.name + " · v" + voice.version));
    card.append(node("small", voice.active ? "사용 중" : "사용 중지"), player(voice.sampleId));
    card.append(button("설정 수정", async () => {
      $("editor-target").value = voice.id;
      edit(voice);
      $("design-panel").open = true;
      design.scrollIntoView({behavior: "smooth"});
    }), button("버전 보기", async () => {
      const versions = await api("/" + voice.id + "/versions");
      const list = node("ul");
      for (const version of versions) {
        const row = node("li", "v" + version.version + " · " + new Date(version.updatedAt).toLocaleString("ko-KR", {timeZone: "Asia/Seoul"}));
        row.append(player(version.sampleId));
        list.append(row);
        if (voice.active) {
          const key = voice.id + ":" + version.version;
          if (!dialogueChoices.has(key)) {
            dialogueChoices.set(key, version);
            $("dialogue-voice").add(option(key, voice.profile.name + " · v" + version.version));
          }
        }
      }
      card.querySelector("ul")?.remove();
      card.append(list);
    }), button("HappyWan 참조 등록", async () => {
      const asset = await api("/" + voice.id + "/reference", {});
      card.querySelector("pre")?.remove();
      card.append(node("pre", JSON.stringify(asset.videoOptions, null, 2)));
    }));
    return card;
  }));
}
async function history(reset) {
  if (reset) {
    historyRevision++;
    offset = 0;
  }
  const revision = historyRevision;
  const page = await api("/samples?offset=" + offset);
  if (revision !== historyRevision) return;
  const open = new Map(Array.from(historyGroups, ([name, group]) => [name, group.section.open]));
  if (reset) {
    historyGroups.clear();
    $("history").replaceChildren();
  }
  for (const sample of page.samples) {
    const name = (sample.characterName || sample.profile?.name || "").trim();
    let group = historyGroups.get(name);
    if (!group) {
      const section = node("details");
      const heading = node("summary");
      const title = node("strong", name || "미지정");
      const count = node("small");
      const cards = node("div");
      section.className = "history-group";
      section.open = open.get(name) ?? historyGroups.size === 0;
      cards.className = "cards";
      heading.append(title, count);
      section.append(heading, cards);
      $("history").append(section);
      group = { section, cards, count };
      historyGroups.set(name, group);
    }
    group.cards.append(sampleCard(sample, true));
    group.count.textContent = group.cards.childElementCount + "개";
  }
  if (reset && !page.samples.length) $("history").append(node("p", "생성 이력이 없습니다."));
  $("more").hidden = page.nextOffset === null;
  offset = page.nextOffset;
}
design.addEventListener("submit", (event) => {
  event.preventDefault();
  run(event.submitter, async () => {
    const form = Object.fromEntries(new FormData(design));
    const database = databasePayload();
    notify("음성 후보를 생성하는 중입니다.");
    const data = await api("/design", {
      ...database,
      profile: { ...profile(), language: config.designDefaults.language, accent: config.designDefaults.accent },
      provider: form.provider, mode: form.mode, count: Number(form.count),
      text: $("design-sample").value, targetSeconds: config.designDefaults.targetSeconds,
      seed: form.seed ? Number(form.seed) : null, speaker: form.mode === "preset" ? form.speaker : null,
    });
    $("candidates").replaceChildren(...data.samples.map((sample) => sampleCard(sample)));
    showDatabaseStatus(data.databaseRegistration);
    await history(true);
    notify("음성 후보 " + data.samples.length + "개 생성 완료");
  });
});
$("upload").addEventListener("submit", (event) => {
  event.preventDefault();
  run(event.submitter, async () => {
    const sample = await api("/upload", new FormData(event.target));
    $("candidates").prepend(sampleCard(sample));
    $("design-panel").open = true;
    await history(true);
    notify("음원 업로드 완료");
  });
});
$("binding").addEventListener("submit", (event) => {
  event.preventDefault();
  run(event.submitter, async () => {
    await api("/characters/" + $("character").value, {voiceId: $("default-voice").value || null}, "PUT");
    await refreshLibrary();
    notify("캐릭터 기본 보이스 저장 완료");
  });
});
dialogue.addEventListener("submit", (event) => {
  event.preventDefault();
  run(event.submitter, async () => {
    const form = Object.fromEntries(new FormData(dialogue));
    const database = databasePayload();
    const voice = dialogueChoices.get(form.voice);
    notify("대사 음원을 생성하는 중입니다.");
    const result = await api("/" + voice.id + "/dialogue", {
      ...database,
      version: voice.version, provider: form.provider, text: form.text,
      speaker: form.speaker || null, start: form.start === "" ? null : Number(form.start),
      end: form.end === "" ? null : Number(form.end),
    });
    $("dialogue-result").replaceChildren(sampleCard(result));
    showDatabaseStatus(result.databaseRegistration);
    await history(true);
    notify("대사 음원 생성 완료");
  });
});
$("more").onclick = () => run($("more"), () => history(false));
$("character").onchange = setBinding;
$("editor-target").onchange = () => edit(voiceById($("editor-target").value));
$("save-settings").onclick = () => run($("save-settings"), () => saveVoice(editingSample));
$("preset").onchange = () => {
  const selected = config.characters.find((item) => item.id === $("preset").value);
  if (selected) loadProfile(selected.profile);
};
design.elements.provider.onchange = design.elements.mode.onchange = syncModes;
run(null, async () => {
  config = await api("/config");
  loadDatabaseSettings(config.databaseDefaults);
  for (const id of ["design-provider", "dialogue-provider"]) {
    $(id).replaceChildren(...config.providers.map((provider) => {
      const item = option(provider.id, labels[provider.id] + (provider.configured ? "" : " · 연결 필요"));
      item.disabled = !provider.configured;
      return item;
    }));
  }
  if (!config.providers.some((provider) => provider.configured)) {
    design.querySelector("button[type=submit], button:not([type])").disabled = true;
    dialogue.querySelector("button").disabled = true;
    notify("음원을 업로드할 수 있습니다. 생성하려면 음성 모델 서버 또는 ElevenLabs API 키를 설정하세요.");
  }
  setChoices($("preset"), config.characters.map((item) => option(item.id, item.label)), "직접 입력");
  setChoices($("character"), config.characters.map((item) => option(item.id, item.label)), "캐릭터 선택");
  syncModes();
  await Promise.all([refreshLibrary(), history(true)]);
});
