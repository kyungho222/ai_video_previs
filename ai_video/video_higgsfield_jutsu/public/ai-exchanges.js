// Read only designated instruction fields; user prompts and media are not system text.
export function extractSystemPrompts(body) {
  if (!body || typeof body !== 'object') return [];
  const rows = [], seen = new Set();
  function text(value) {
    if (typeof value === 'string') return value;
    if (Array.isArray(value)) return value.map(text).filter(Boolean).join('\n\n');
    if (value && typeof value === 'object') {
      if (typeof value.text === 'string') return value.text;
      if (Array.isArray(value.parts)) return text(value.parts);
    }
    return '';
  }
  function add(role, value) {
    const content = text(value), key = role + '\n' + content;
    if (!content.trim() || seen.has(key)) return;
    seen.add(key); rows.push({role, text: content});
  }
  for (const value of [body.instructions, body.system, body.systemInstruction, body.system_instruction,
                       body.config?.systemInstruction, body.config?.system_instruction]) add('system', value);
  for (const messages of [body.messages, body.input]) {
    if (!Array.isArray(messages)) continue;
    for (const message of messages) {
      if (message?.role === 'system' || message?.role === 'developer') add(message.role, message.content);
    }
  }
  return rows;
}

// One viewer per job; JSON is always rendered as text, never as HTML.
export function createAiExchangeViewer(container, label, jobId) {
  const details = document.createElement('details');
  details.className = 'ai-exchanges';
  details.dataset.jobId = jobId;
  const summary = document.createElement('summary');
  const note = document.createElement('p');
  note.textContent = '모델에 전송한 JSON과 원본 반환값입니다. 인증정보·바이너리·서명 URL은 숨깁니다. 과거 작업에는 기록이 없을 수 있습니다.';
  const input = document.createElement('details');
  const inputTitle = document.createElement('summary');
  inputTitle.textContent = '사용자 요청사항 JSON';
  const inputJson = document.createElement('pre');
  input.append(inputTitle, inputJson);
  const select = document.createElement('select');
  select.setAttribute('aria-label', label + ' AI 호출 선택');
  const status = document.createElement('p');
  const panels = document.createElement('div');
  panels.className = 'ai-exchange-panels';
  const request = document.createElement('pre'), response = document.createElement('pre');
  for (const [title, element] of [['요청 JSON', request], ['반환 JSON', response]]) {
    const section = document.createElement('section'), heading = document.createElement('h3');
    heading.textContent = title;
    element.tabIndex = 0;
    element.setAttribute('aria-label', label + ' ' + title);
    section.append(heading, element);
    panels.append(section);
  }
  details.append(summary, note, input, select, status, panels);
  const mapping = document.createElement('details'), mappingTitle = document.createElement('summary');
  mappingTitle.textContent = '에셋 연결·가시성 상세 JSON';
  const mappingJson = document.createElement('pre');
  const originalImages = document.createElement('div');
  mappingJson.tabIndex = 0;
  mapping.append(mappingTitle, originalImages, mappingJson);
  details.append(mapping);
  container.append(details);
  const rows = new Map();
  const labels = {running: '응답 대기', completed: '완료', failed: '실패'};
  function render() {
    const row = rows.get(select.value);
    status.textContent = row ? [row.stage, row.model, labels[row.status] || row.status,
      row.httpStatus ? 'HTTP ' + row.httpStatus : '',
      row.latencyMs !== undefined ? row.latencyMs + 'ms' : ''].filter(Boolean).join(' · ') : '아직 수집된 AI 호출 기록이 없습니다.';
    request.textContent = row ? JSON.stringify({endpoint: row.endpoint, body: row.request}, null, 2) : '';
    response.textContent = row ? JSON.stringify(row.response ?? row.error ?? {status: '응답 대기'}, null, 2) : '';
  }
  select.onchange = render;
  function update(entries = [], userInput = {}, assetMapping = {}) {
    const previous = select.value;
    for (const row of entries) if (row?.id) rows.set(row.id, row);
    select.replaceChildren(...[...rows.values()].map((row, index) =>
      new Option((index + 1) + '. ' + row.stage + ' · ' + (row.model || '') + ' · ' + (labels[row.status] || row.status), row.id)));
    if (rows.has(previous)) select.value = previous;
    inputJson.textContent = JSON.stringify(userInput, null, 2);
    mappingJson.textContent = JSON.stringify(assetMapping, null, 2);
    mapping.hidden = !assetMapping || !Object.keys(assetMapping).length;
    originalImages.replaceChildren(...(assetMapping?.registeredAssets || []).flatMap(asset => {
      if (!/^\/api\/video\/assets\/[a-zA-Z0-9-]+$/.test(asset.originalImageUrl || '')) return [];
      const link = document.createElement('a'), image = document.createElement('img');
      link.href = asset.originalImageUrl;
      link.target = '_blank'; link.rel = 'noopener';
      image.src = asset.originalImageUrl; image.alt = asset.name || asset.assetId;
      image.loading = 'lazy'; image.style.maxWidth = '160px'; image.style.maxHeight = '120px';
      link.append(image); return [link];
    }));
    summary.textContent = label + ' AI 요청·반환 JSON (' + rows.size + '회) · ' + jobId.slice(0, 8);
    render();
  }
  update();
  return {update, element: details};
}
