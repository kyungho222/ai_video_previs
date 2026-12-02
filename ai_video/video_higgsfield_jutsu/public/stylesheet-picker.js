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
    section.append(heading, list);
    groups.append(section);
    sections.set(role, list);
  }
  const more = document.createElement('button');
  more.type = 'button';
  more.textContent = '더 보기';
  more.hidden = true;
  root.append(legend, toolbar, help, status, groups, more);
  let busy = false, loaded = false, items = [], nextOffset = null;
  const buttons = [];

  function update() {
    const locked = busy || isLocked();
    load.disabled = locked;
    more.disabled = locked;
    for (const {button, item} of buttons) {
      const selected = isSelected(item.id);
      button.disabled = locked || !item.hasImage || item.enabled === false || selected;
      button.textContent = selected ? '선택됨' : item.enabled === false ? '연결 준비 중' : item.hasImage ? '선택' : '이미지 없음';
    }
  }

  function setBusy(value) {
    busy = value;
    onStateChange();
    update();
  }

  function render() {
    buttons.length = 0;
    for (const [role, list] of sections) {
      list.replaceChildren();
      for (const item of items.filter(item => item.role === role)) {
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
        empty.textContent = loaded ? '등록된 항목이 없습니다.' : '목록을 조회하세요.';
        list.append(empty);
      }
    }
    more.hidden = nextOffset === null;
    update();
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
