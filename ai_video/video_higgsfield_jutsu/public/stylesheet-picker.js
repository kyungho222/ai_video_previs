// Metadata-only selection; originals are imported when video generation is submitted.
export function createStylesheetPicker({request, isLocked, canAdd, isSelected, onSelect, onStateChange}) {
  const root = document.createElement('fieldset');
  root.className = 'stylesheet-picker';
  const legend = document.createElement('legend');
  legend.textContent = '이미지 가져오기 · 디자인시트';
  const toolbar = document.createElement('div');
  toolbar.className = 'stylesheet-toolbar';
  const load = document.createElement('button');
  load.type = 'button';
  load.textContent = '목록 조회';
  toolbar.append(load);
  const help = document.createElement('p');
  help.className = 'wan-help';
  help.textContent = '목록 조회·선택 시에는 다운로드하지 않습니다. 영상 생성 버튼을 누르면 선택한 원본을 가져와 적용합니다. 등록 도메인으로 채티관리자·일반 계정 저장소를 구분합니다.';
  const status = document.createElement('p');
  status.className = 'wan-feedback';
  status.setAttribute('role', 'status');
  const groups = document.createElement('div');
  groups.className = 'stylesheet-groups';
  const sections = new Map();
  for (const [role, label] of [['background', '배경'], ['object', '사물'], ['character', '캐릭터']]) {
    const section = document.createElement('section');
    const heading = document.createElement('h4');
    heading.textContent = label;
    const list = document.createElement('div');
    list.className = 'stylesheet-items';
    const search = document.createElement('input');
    search.type = 'search';
    search.className = 'stylesheet-search';
    search.placeholder = label + ' 검색';
    search.setAttribute('aria-label', search.placeholder);
    search.maxLength = 100;
    const searchMore = document.createElement('button');
    searchMore.type = 'button';
    searchMore.textContent = '검색 결과 더 보기';
    searchMore.hidden = true;
    const state = {list, search, searchMore, query: '', results: [], nextOffset: null, buttons: []};
    search.addEventListener('keydown', event => {
      if (event.key === 'Enter' && !event.isComposing) event.preventDefault();
    });
    search.addEventListener('input', event => {
      if (!event.isComposing) scheduleSearch(role, state);
    });
    search.addEventListener('compositionend', () => scheduleSearch(role, state));
    searchMore.onclick = () => searchList(role, state, true);
    section.append(heading, search, list, searchMore);
    groups.append(section);
    sections.set(role, state);
  }
  const more = document.createElement('button');
  more.type = 'button';
  more.textContent = '더 보기';
  more.hidden = true;
  root.append(legend, toolbar, help, status, groups, more);
  let busy = false, loaded = false, items = [], nextOffset = null;

  function update() {
    const locked = busy || isLocked();
    load.disabled = locked;
    more.disabled = locked;
    for (const state of sections.values()) {
      state.searchMore.disabled = locked || state.searching;
      for (const {button, item} of state.buttons) {
        const selected = isSelected(item.id);
        button.disabled = locked || !item.hasImage || item.enabled === false || selected;
        button.textContent = selected ? '선택됨' : item.enabled === false ? '연결 준비 중' : item.hasImage ? '선택' : '이미지 없음';
      }
    }
  }

  function setBusy(value) {
    busy = value;
    onStateChange();
    update();
  }

  function renderSection(role, state) {
    const {list, query, results, buttons, searchMore} = state;
    buttons.length = 0;
    list.replaceChildren();
    for (const item of query ? results : items.filter(item => item.role === role)) {
      const card = document.createElement('div');
      card.className = 'stylesheet-item';
      const title = document.createElement('strong');
      title.textContent = item.label || '이름 없음';
      const description = document.createElement('p');
      description.textContent = item.description || '설명 없음';
      const button = document.createElement('button');
      button.type = 'button';
      button.onclick = () => {
        if (busy || isLocked() || item.enabled === false || isSelected(item.id)) return;
        if (!canAdd()) { status.textContent = '이미지 에셋은 합계 10개까지 추가할 수 있습니다.'; return; }
        onSelect({role: item.role, name: item.label || '디자인시트',
          stylesheet: {id: item.id, host: item.host}});
        status.textContent = (item.label || '이미지') + ' 선택 완료 · 영상 생성 요청 시 원본을 가져옵니다.';
        update();
      };
      const host = document.createElement('span');
      host.className = 'wan-help';
      host.textContent = item.host || '등록 도메인 없음';
      card.append(title, description, host, button);
      list.append(card);
      buttons.push({button, item});
    }
    if (!list.childElementCount) {
      const empty = document.createElement('p');
      empty.className = 'wan-help';
      empty.textContent = query
        ? state.error || (state.searching ? '검색 중…' : '검색 결과가 없습니다.')
        : loaded ? '등록된 항목이 없습니다.' : '목록을 조회하세요.';
      list.append(empty);
    }
    searchMore.hidden = !query || state.nextOffset === null;
  }

  function render() {
    for (const [role, state] of sections) renderSection(role, state);
    more.hidden = nextOffset === null;
    update();
  }

  function scheduleSearch(role, state) {
    const query = state.search.value.trim();
    if (query === state.query && !state.error) return;
    clearTimeout(state.timer);
    state.controller?.abort();
    Object.assign(state, {query, results: [], nextOffset: null, searching: Boolean(query), error: ''});
    renderSection(role, state);
    update();
    if (query) state.timer = setTimeout(() => void searchList(role, state), 200);
  }

  async function searchList(role, state, append = false) {
    if (append && (state.searching || state.nextOffset === null || isLocked())) return;
    const controller = new AbortController();
    state.controller = controller;
    state.searching = true;
    state.error = '';
    update();
    const params = new URLSearchParams({role, q: state.query, offset: append ? state.nextOffset : 0});
    try {
      const data = await request('/api/video/stylesheets?' + params, {signal: controller.signal});
      if (controller.signal.aborted) return;
      state.results = append ? [...state.results, ...data.items] : data.items;
      state.nextOffset = data.nextOffset ?? null;
    } catch (error) {
      if (!controller.signal.aborted) {
        state.error = error.message;
        if (append) status.textContent = error.message;
      }
    } finally {
      if (!controller.signal.aborted) {
        state.searching = false;
        renderSection(role, state);
        update();
      }
    }
  }

  async function fetchList(append = false) {
    if (busy || isLocked()) return;
    const offset = append ? nextOffset : 0;
    if (offset === null) return;
    setBusy(true);
    status.textContent = '디자인시트 목록을 조회합니다…';
    try {
      const data = await request('/api/video/stylesheets?offset=' + offset);
      items = offset ? [...items, ...data.items] : data.items;
      loaded = true;
      nextOffset = data.nextOffset ?? null;
      status.textContent = data.enabled ? items.length + '개 항목 · 이름과 설명을 확인한 뒤 선택하세요.' : data.message;
      render();
    } catch (error) { status.textContent = error.message; }
    finally { setBusy(false); }
  }
  load.onclick = () => fetchList();
  more.onclick = () => fetchList(true);
  render();
  return {element: root, update, get busy() { return busy; }};
}
