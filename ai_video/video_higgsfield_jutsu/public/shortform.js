const COMMON_SECTIONS = {settings:'기본 설정', voices:'캐릭터 및 보이스', camera:'카메라', conditions:'음성 및 연출 조건'};
const SCENE_HEADING = /^(?:씬|장면|scene|shot)\s*\d+\b/i;
const GUIDE_TITLE = '공통 연출 가이드';
const GUIDE_HEADING = /^(?:씬|장면)\s*\d+[.：:]?\s+공통 연출 가이드$/;

const commonBlocks = (common, keys) => keys.filter(key => common[key]?.trim())
  .map(key => '## '+COMMON_SECTIONS[key]+'\n'+common[key].trim()).join('\n\n');
const scenarioBanner = (title, summary) => [title && '제목: '+title, summary && '개요: '+summary]
  .filter(Boolean).join('\n\n');

// Only explicit level-two headings outside quoted dialogue own sections.
function promptBlocks(text) {
  const blocks = [{heading:'', lines:[]}];
  let quoted = false, curly = false;
  for (const line of text.split('\n')) {
    const heading = !quoted && !curly && line.match(/^##\s+(.+?)\s*$/);
    if (heading) blocks.push({heading:heading[1], lines:[]});
    else blocks.at(-1).lines.push(line);
    if ((line.match(/(?<!\\)"/g) || []).length % 2) quoted = !quoted;
    if (line.includes('“')) curly = true;
    if (line.includes('”')) curly = false;
  }
  return blocks.map(block => ({heading:block.heading, body:block.lines.join('\n').trim()}));
}

export function splitScenarioCards(source) {
  const common = Object.fromEntries(Object.keys(COMMON_SECTIONS).map(key => [key,'']));
  const cards = source.map((card,index) => {
    const blocks = promptBlocks(card.prompt);
    const sceneIndices = blocks.flatMap((block,i) => SCENE_HEADING.test(block.heading) && !GUIDE_HEADING.test(block.heading) ? [i] : []);
    // Without a unique explicit scene boundary, preserve the original content.
    if (sceneIndices.length !== 1) return {...card};
    const boundary = sceneIndices[0];
    const guide = blocks.findIndex((block,i) => i > boundary && GUIDE_HEADING.test(block.heading));
    const sharedTail = blocks.some((block,i) => i > boundary && block.heading === COMMON_SECTIONS.conditions);
    const kept = [];
    blocks.forEach((block,i) => {
      const key = Object.keys(COMMON_SECTIONS).find(key => COMMON_SECTIONS[key] === block.heading);
      const shared = key && ((i < boundary && ['settings','voices'].includes(key)) ||
        (index === source.length-1 && i > boundary &&
          (guide >= 0 ? i > guide && ['camera','conditions'].includes(key)
            : key === 'conditions' || (key === 'camera' && sharedTail))));
      if (shared) common[key] = [common[key],block.body].filter(Boolean).join('\n\n');
      else {
        const heading = i === boundary || i === guide ? '' : block.heading;
        kept.push([heading && '## '+heading,block.body].filter(Boolean).join('\n'));
      }
    });
    return {...card,prompt:kept.filter(Boolean).join('\n\n')};
  });
  return {cards,common};
}

export function assembleScenarioCards(cards, common = {}) {
  if (!cards.length) return [];
  const guide = commonBlocks(common, ['camera','conditions']);
  return cards.map((card,index) => ({title:card.title, prompt:[
    index === 0 && commonBlocks(common, ['settings','voices']),
    promptBlocks(card.prompt).some(block => SCENE_HEADING.test(block.heading))
      ? card.prompt.trim() : '## 씬 '+(index+1)+'. '+card.title+'\n'+card.prompt.trim(),
    index === cards.length-1 && guide && '## 씬 '+(cards.length+1)+'. '+GUIDE_TITLE+'\n'+guide
  ].filter(Boolean).join('\n\n')}));
}

export function scenarioEditorCards(source, {title='',summary=''} = {}) {
  const banner = scenarioBanner(title, summary);
  const {cards,common}=splitScenarioCards(source.map((card,index) => {
    if (index === 0 && banner && card.prompt.startsWith(banner+'\n\n')) {
      return {...card,prompt:card.prompt.slice(banner.length).trimStart()};
    }
    return card;
  }));
  const preamble = commonBlocks(common, ['settings','voices']);
  if (preamble && cards.length) {
    cards[0].prompt = preamble+'\n\n## 씬 1. '+cards[0].title+'\n'+cards[0].prompt;
  }
  const prompt = commonBlocks(common, ['camera','conditions']);
  return [...cards.map(card=>({...card,kind:'scene'})),
    ...(prompt ? [{title:GUIDE_TITLE,prompt,kind:'context'}] : [])];
}

export function assembleEditorCards(rows) {
  const {cards,common}=splitScenarioCards(rows.filter(row=>row.kind!=='context'));
  const remaining=[];
  for(const row of rows.filter(row=>row.kind==='context')) {
    const unknown=[];
    for(const block of promptBlocks(row.prompt)) {
      const key=Object.keys(COMMON_SECTIONS).find(key=>COMMON_SECTIONS[key]===block.heading);
      if(key) common[key]=[common[key],block.body].filter(Boolean).join('\n\n');
      else if (!GUIDE_HEADING.test(block.heading)) unknown.push([block.heading && '## '+block.heading,block.body].filter(Boolean).join('\n'));
    }
    const text=unknown.filter(Boolean).join('\n\n');
    if(text)remaining.push('## '+(row.title || '추가 설정')+'\n'+text);
  }
  const saved=assembleScenarioCards(cards,common);
  if(saved.length && remaining.length)saved.at(-1).prompt+='\n\n'+remaining.join('\n\n');
  return saved;
}

export function scenarioPrompt({title, summary, cards}) {
  const banner = scenarioBanner(title, summary);
  const directions = cards.map((scene, index) => {
    let heading = scene.title.trim();
    const prefix = /^(?:(?:장면|scene|shot|카드|card)\s*\d+\s*[.:：)\-]?\s*|\d+\s*[.)]\s+)/i;
    while (prefix.test(heading)) heading = heading.replace(prefix, '');
    if (promptBlocks(scene.prompt).some(block => SCENE_HEADING.test(block.heading))) {
      return index === 0 && banner && scene.prompt.startsWith(banner+'\n\n')
        ? scene.prompt.slice(banner.length).trimStart() : scene.prompt;
    }
    return '장면 ' + (index + 1) + (heading ? '. ' + heading : '') + '\n' + scene.prompt;
  }).join('\n\n');
  return ['아래 장면 순서대로 숏폼 프리비즈를 만들어 주세요.',
    banner, directions].filter(Boolean).join('\n\n');
}

export function initShortform({request, getWorkSettings, setPrevisBusy, prepareScenario}) {
  const find = id => document.getElementById('sf-' + id);
  const fields = find('fields');
  const scenes = find('scenes');
  const exchange = [{}];
  const step = 0;
  let busy = false;
  let scenarioSessionId = null;

  function scenario() {
    return [...scenes.children].map(row => {
      const title = row.querySelector('input').value.trim();
      const prompt = row.querySelector('textarea').value.trim();
      return {title, prompt,kind:row.dataset.kind || 'scene'};
    }).filter(scene => scene.title || scene.prompt);
  }

  function renderExchange() {
    for (const key of ['payload', 'response']) {
      const text = exchange[step][key] ?? '';
      const panel = find(key);
      if (panel.textContent !== text) panel.textContent = text;
    }
  }

  function trace(index, key, value) {
    exchange[index][key] = JSON.stringify(value, null, 2);
    if (key === 'payload') delete exchange[index].response;
    if (index === step) renderExchange();
  }

  function render() {
    const content = scenario();
    find('draft').disabled = busy || !find('title').value.trim() || !find('summary').value.trim();
    find('generate').disabled = busy || !content.some(card=>card.kind!=='context');
    fields.disabled = busy;
    find('reset').disabled = busy;
    renderExchange();
    [...scenes.children].forEach((row, index, rows) => {
      const number = index + 1;
      row.querySelector('.sf-index').textContent = number;
      row.querySelector('input').setAttribute('aria-label', '장면 ' + number + ' 제목');
      row.querySelector('textarea').setAttribute('aria-label', '장면 ' + number + ' 내용');
      row.querySelector('.sf-remove').setAttribute('aria-label', '장면 ' + number + ' 삭제');
      const [up, down] = row.querySelectorAll('[data-move]');
      up.disabled = index === 0 || row.dataset.kind==='context';
      down.disabled = index === rows.length - 1 || row.dataset.kind==='context' || rows[index+1]?.dataset.kind==='context';
      up.setAttribute('aria-label', '장면 ' + number + ' 위로 이동');
      down.setAttribute('aria-label', '장면 ' + number + ' 아래로 이동');
    });
  }

  function edited() {
    render();
  }

  function addScene({title = '', prompt = '',kind = 'scene'} = {}) {
    const row = find('scene').content.firstElementChild.cloneNode(true);
    row.dataset.kind=kind;
    row.querySelector('input').value = title;
    const promptField = row.querySelector('textarea');
    if(kind==='context')promptField.maxLength=8000;
    promptField.value = prompt;
    promptField.setSelectionRange(0, 0);
    row.querySelector('.sf-remove').onclick = () => {
      row.remove();
      if (![...scenes.children].some(row=>row.dataset.kind!=='context')) addScene();
      edited();
      find('add').focus();
    };
    row.querySelector('[data-move="-1"]').onclick = () => {
      row.previousElementSibling?.before(row);
      edited();
      row.querySelector('input').focus();
    };
    row.querySelector('[data-move="1"]').onclick = () => {
      row.nextElementSibling?.after(row);
      edited();
      row.querySelector('input').focus();
    };
    const context=[...scenes.children].find(row=>row.dataset.kind==='context');
    if(kind!=='context' && context)context.before(row);
    else scenes.append(row);
    return row;
  }

  function reset() {
    scenarioSessionId = null;
    exchange[0] = {};
    find('status').textContent = '';
    renderExchange();
    find('title').value = '';
    find('summary').value = '';
    scenes.replaceChildren();
    addScene();
    render();
  }

  fields.addEventListener('input', edited);
  find('reset').onclick = reset;
  find('add').onclick = () => {
    const row = addScene();
    render();
    row.querySelector('input').focus();
  };
  find('draft').onclick = async () => {
    if (busy) return;
    const title = find('title').value.trim();
    const summary = find('summary').value.trim();
    const settings = getWorkSettings();
    if (!title || !summary) return;
    if (!settings.model) {
      find('status').textContent = '채팅 모델을 확인한 뒤 다시 시도하세요.';
      return;
    }
    busy = true;
    setPrevisBusy(true);
    find('draft').textContent = '시나리오 생성 중…';
    find('status').textContent = 'AI가 시나리오를 작성하고 있습니다…';
    render();
    let firstGeneratedRow;
    const payload = {title, summary, ...settings};
    trace(0, 'payload', payload);
    try {
      const result = await request('/api/shortform/scenario', {
        method: 'POST',
        headers: {'content-type': 'application/json'},
        body: JSON.stringify(payload)
      });
      trace(0, 'response', result);
      const generated = result.scenes;
      if (!Array.isArray(generated) || generated.length < 3 || generated.length > 40) {
        throw new Error('AI가 완성된 씬을 최소 3개 반환해야 합니다(최대 40개). 다시 시도하세요.');
      }
      scenes.replaceChildren();
      scenarioSessionId = result.sessionId;
      [firstGeneratedRow] = scenarioEditorCards(generated,{title,summary}).map(scene => addScene(scene));
      find('status').textContent = '시나리오 카드 ' + generated.length + '개를 생성했습니다.';
    } catch (error) {
      trace(0, 'response', {error: error.message});
      find('status').textContent = error.message;
    } finally {
      busy = false;
      setPrevisBusy(false);
      find('draft').textContent = '시나리오 생성';
      render();
      firstGeneratedRow?.querySelector('input').focus();
    }
  };
  find('generate').onclick = async () => {
    if (busy) return;
    const title = find('title').value.trim();
    const summary = find('summary').value.trim();
    const cards = scenario();
    const savedCards = assembleEditorCards(cards.map((scene,index) => ({...scene,title:scene.title || '장면 '+(index+1)})));
    const sceneTitles = savedCards.map(scene=>scene.title);
    const prompt = scenarioPrompt({title, summary, cards:savedCards});
    if (prompt.length > 8000) {
      find('status').textContent = '제목과 장면 내용을 줄여 전체 요청을 8,000자 이내로 작성하세요.';
      return;
    }
    if (!getWorkSettings().model) {
      find('status').textContent = '채팅 모델을 확인한 뒤 다시 시도하세요.';
      return;
    }
    busy = true;
    render();
    try {
      if (scenarioSessionId) {
        await request('/api/shortform/scenario/' + encodeURIComponent(scenarioSessionId), {
          method: 'PUT',
          headers: {'content-type': 'application/json'},
          body: JSON.stringify({scenes: savedCards})
        });
      }
      const transition = prepareScenario({prompt, sceneTitles, sessionId: scenarioSessionId});
      find('status').textContent = transition?.queued
        ? '진행 중인 작업이 끝나면 새 시나리오로 전환합니다. 추가 요청 없이 보내기를 눌러도 생성됩니다.'
        : '시나리오를 임시 저장했습니다. 프리비즈 탭에서 확인한 뒤 보내기를 누르세요. 추가 요청사항은 선택입니다.';
    } catch (error) {
      find('status').textContent = error.message;
    } finally {
      busy = false;
      render();
    }
  };

  reset();
}
