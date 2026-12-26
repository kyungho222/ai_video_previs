const COMMON_SECTIONS = {settings:'기본 설정', characters:'캐릭터', voices:'캐릭터 및 보이스', camera:'공통 카메라', music:'음악', conditions:'음성 및 연출 조건'};
const SCENE_HEADING = /^(?:씬|장면|scene|shot)\s*\d+\b/i;
const GUIDE_TITLE = '공통 연출 가이드';
const GUIDE_HEADING = /^(?:씬|장면)\s*\d+[.：:]?\s+공통 연출 가이드$/;

const commonBlocks = (common, keys) => keys.filter(key => common[key]?.trim())
  .map(key => '## '+COMMON_SECTIONS[key]+'\n'+common[key].trim()).join('\n\n');
const scenarioBanner = (title, summary) => [title && '# '+title, summary && '개요: '+summary]
  .filter(Boolean).join('\n\n');
const commonKeys = Object.keys(COMMON_SECTIONS);

function stripScenarioBanner(prompt, title, summary) {
  const banner = scenarioBanner(title, summary);
  for (const variant of [banner, banner.replace(/^# /, '제목: '), scenarioBanner('', summary)]) {
    if (variant && prompt.startsWith(variant+'\n\n')) return prompt.slice(variant.length).trimStart();
  }
  return prompt;
}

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
  const common = Object.fromEntries(commonKeys.map(key => [key,'']));
  const allBlocks = source.map(card => promptBlocks(card.prompt));
  const finalBlocks = allBlocks.at(-1) || [];
  const cards = source.map((card,index) => {
    const blocks = allBlocks[index];
    const sceneIndices = blocks.flatMap((block,i) => SCENE_HEADING.test(block.heading) && !GUIDE_HEADING.test(block.heading) ? [i] : []);
    // Without a unique explicit scene boundary, preserve the original content.
    if (sceneIndices.length !== 1) return {...card};
    const boundary = sceneIndices[0];
    const guide = blocks.findIndex((block,i) => i > boundary && GUIDE_HEADING.test(block.heading));
    const conditions = blocks.findIndex((block,i) => i > boundary && block.heading === COMMON_SECTIONS.conditions);
    const legacyCamera = index === source.length-1 && conditions >= 0 &&
      !blocks.slice(boundary+1).some(block => commonKeys.slice(0,-1)
        .some(key => COMMON_SECTIONS[key] === block.heading));
    const kept = [];
    blocks.forEach((block,i) => {
      let key = commonKeys.find(key => COMMON_SECTIONS[key] === block.heading);
      if (block.heading === '카메라' && ((guide >= 0 && i > guide) ||
          (legacyCamera && Math.abs(i-conditions) === 1))) key = 'camera';
      const repeated = finalBlocks.some(tail => tail.heading === block.heading && tail.body === block.body);
      if (key && (i < boundary || index === source.length-1 || repeated)) {
        const entries = [common[key],block.body].filter(Boolean);
        common[key] = [...new Set(entries)].join('\n\n');
      } else {
        const heading = i === boundary || i === guide ? '' : block.heading;
        kept.push([heading && '## '+heading,block.body].filter(Boolean).join('\n'));
      }
    });
    return {...card,prompt:kept.filter(Boolean).join('\n\n').replace(/\n[ \t]*---[ \t]*$/, '').trimEnd()};
  });
  return {cards,common};
}

export function assembleScenarioCards(cards, common = {}) {
  if (!cards.length) return [];
  const footer = commonBlocks(common, commonKeys);
  return cards.map((card,index) => ({title:card.title, ...(card.direction?.trim() ? {direction:card.direction.trim()} : {}), prompt:[
    promptBlocks(card.prompt).some(block => SCENE_HEADING.test(block.heading))
      ? card.prompt.trim() : '## 씬 '+(index+1)+'. '+card.title+'\n'+card.prompt.trim(),
    index === cards.length-1 && footer && '---\n\n'+footer
  ].filter(Boolean).join('\n\n')}));
}

const SCENE_TIME_SUFFIX = /[ \t]*(?:\([ \t]*\d+(?:\.\d+)?[ \t]*(?:초|s(?:ec(?:onds?)?)?)?[ \t]*(?:[~～–—-]|to)[ \t]*\d+(?:\.\d+)?[ \t]*(?:초|s(?:ec(?:onds?)?)?)?[ \t]*\)|[ \t]+\d+(?:\.\d+)?[ \t]*(?:초|s(?:ec(?:onds?)?)?)?[ \t]*(?:[~～–—-]|to)[ \t]*\d+(?:\.\d+)?[ \t]*(?:초|s(?:ec(?:onds?)?)?))[ \t]*$/i;

function sceneBodyTime(card, suffix) {
  const titleTime = card.title.match(SCENE_TIME_SUFFIX);
  const time = titleTime?.[0] || suffix;
  if (!time) return card;
  const [start, end] = time.match(/\d+(?:\.\d+)?/g).map(Number);
  if (!(start < end)) return card;
  const prose = card.prompt.replace(/"[^"\\]*(?:\\.[^"\\]*)*"|“[^”]*”/g, '');
  const bodyHasTime = /^[ \t]*(?:[-*][ \t]+)?(?:시간|time)[ \t]*[:：]/im.test(prose);
  return {...card, title:titleTime ? card.title.slice(0,titleTime.index).trimEnd() : card.title,
    prompt:bodyHasTime ? card.prompt : `- 시간: ${start}~${end}초\n${card.prompt}`};
}

export function scenarioEditorCards(source, {title='',summary=''} = {}) {
  const {cards,common} = splitScenarioCards(source.map((card,index) =>
    index === 0 ? {...card,prompt:stripScenarioBanner(card.prompt,title,summary)} : card));
  const prompt = commonBlocks(common, commonKeys);
  return [...cards.map((card,index) => {
    const headings = promptBlocks(source[index].prompt)
      .filter(block => SCENE_HEADING.test(block.heading) && !GUIDE_HEADING.test(block.heading));
    const suffix = headings.length === 1 ? headings[0].heading.match(SCENE_TIME_SUFFIX)?.[0] : undefined;
    return {...(headings.length <= 1 ? sceneBodyTime(card,suffix) : card),kind:'scene'};
  }), ...(prompt ? [{title:GUIDE_TITLE,prompt,kind:'context'}] : [])];
}

export function assembleEditorCards(rows) {
  const sceneRows = rows.filter(row => row.kind !== 'context');
  const {cards,common}=splitScenarioCards(sceneRows.map(row => row.timing?.trim()
    ? {...row, prompt:row.prompt.trimEnd()+'\n- 시간: '+row.timing.trim()} : row));
  const remaining=[];
  for(const row of rows.filter(row=>row.kind==='context')) {
    const unknown=[];
    for(const block of promptBlocks(row.prompt)) {
      const key=commonKeys.find(key=>COMMON_SECTIONS[key]===block.heading);
      if(key) common[key]=[common[key],block.body].filter(Boolean).join('\n\n');
      else if (!GUIDE_HEADING.test(block.heading)) unknown.push([block.heading && '## '+block.heading,block.body].filter(Boolean).join('\n'));
    }
    const text=unknown.filter(Boolean).join('\n\n');
    if(text)remaining.push('## '+(row.title || '추가 설정')+'\n'+text);
  }
  const saved=assembleScenarioCards(cards.map(card => sceneBodyTime(card)),common);
  if(saved.length && remaining.length)saved.at(-1).prompt+='\n\n'+remaining.join('\n\n');
  return saved;
}

export function scenarioPrompt({title, summary, cards}) {
  const banner = scenarioBanner(title, '');
  const directions = cards.map((scene, index) => {
    const prompt = index === 0 ? stripScenarioBanner(scene.prompt,title,summary) : scene.prompt;
    let heading = scene.title.trim();
    const prefix = /^(?:(?:장면|scene|shot|카드|card)\s*\d+\s*[.:：)\-]?\s*|\d+\s*[.)]\s+)/i;
    while (prefix.test(heading)) heading = heading.replace(prefix, '');
    if (promptBlocks(prompt).some(block => SCENE_HEADING.test(block.heading))) {
      return prompt;
    }
    return '장면 ' + (index + 1) + (heading ? '. ' + heading : '') + '\n' + prompt;
  }).join('\n\n');
  return [banner, directions].filter(Boolean).join('\n\n');
}

export function initShortform({request, getWorkSettings, setPrevisBusy, prepareScenario, invalidateScenario}) {
  const find = id => document.getElementById('sf-' + id);
  const fields = find('fields');
  const scenes = find('scenes');
  const directionsButton = find('directions');
  const exchange = [{}];
  const step = 0;
  let busy = false;
  let scenarioSessionId = null;
  let screenplaySettings;
  const draftButton = find('draft');
  const screenplayButton = find('draft-screenplay');
  const screenplayPanel = find('screenplay-panel');

  function showScreenplay(markdown = '') {
    if (!screenplayPanel) return;
    find('screenplay').textContent = markdown;
    screenplayPanel.hidden = !markdown;
    screenplayPanel.open = Boolean(markdown);
  }

  function sceneRows() {
    return [...scenes.children].filter(row => row.dataset.kind !== 'context' &&
      (row.querySelector('input').value.trim() || row.querySelector('textarea').value.trim()));
  }

  function scenario() {
    return [...scenes.children].map(row => {
      const title = row.querySelector('input').value.trim();
      const prompt = row.querySelector('textarea').value.trim();
      return {title, prompt, kind:row.dataset.kind || 'scene',
        timing:row.querySelector('.sf-timing')?.value ?? '', direction:row.querySelector('.sf-direction')?.value ?? ''};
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
    draftButton.disabled = busy || !find('title').value.trim() || !find('summary').value.trim();
    if (screenplayButton) screenplayButton.disabled = draftButton.disabled;
    find('generate').disabled = busy || !content.some(card=>card.kind!=='context');
    if (directionsButton) directionsButton.disabled = busy || !sceneRows().length;
    fields.disabled = busy;
    find('reset').disabled = busy;
    renderExchange();
    [...scenes.children].forEach((row, index, rows) => {
      const number = index + 1;
      const context = row.dataset.kind === 'context';
      const label = context ? GUIDE_TITLE : '장면 ' + number;
      const badge = row.querySelector('.sf-index');
      badge.hidden = context;
      badge.textContent = context ? '' : number;
      row.querySelector('input').setAttribute('aria-label', label + ' 제목');
      row.querySelector('textarea').setAttribute('aria-label', label + ' 내용');
      row.querySelector('.sf-remove').setAttribute('aria-label', label + ' 삭제');
      const [up, down] = row.querySelectorAll('[data-move]');
      up.disabled = index === 0 || row.dataset.kind==='context';
      down.disabled = index === rows.length - 1 || row.dataset.kind==='context' || rows[index+1]?.dataset.kind==='context';
      up.setAttribute('aria-label', '장면 ' + number + ' 위로 이동');
      down.setAttribute('aria-label', '장면 ' + number + ' 아래로 이동');
    });
  }

  function edited(event) {
    invalidateScenario?.();
    if (event?.target) {
      const row = event.target.closest('.sf-scene-row');
      if (row && event.target.matches('.sf-direction')) {
        row.dataset.manualDirection = 'true';
        row.dataset.stale = '';
      } else {
        const affected = row && row.dataset.kind !== 'context' ? [row] : sceneRows();
        for (const item of affected) {
          if (item.querySelector('.sf-direction')?.value.trim()) item.dataset.stale = 'true';
        }
      }
    }
    for (const row of scenes.children) {
      const directionSummary = row.querySelector('.sf-direction-panel summary');
      if (directionSummary) directionSummary.textContent = row.dataset.stale
        ? '씬 연출 및 시간 설정 · 시나리오 변경됨' : '씬 연출 및 시간 설정';
    }
    render();
  }

  function addScene({title = '', prompt = '', direction = '', kind = 'scene'} = {}) {
    const row = find('scene').content.firstElementChild.cloneNode(true);
    row.dataset.kind=kind;
    const directionPanel = row.querySelector('.sf-direction-panel');
    if (directionPanel) {
      directionPanel.hidden = kind === 'context';
      directionPanel.querySelector('.sf-direction').value = direction;
      directionPanel.querySelector('.sf-redesign').onclick = () => generateDirections(row);
    }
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
    screenplaySettings = undefined;
    showScreenplay();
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
  find('reset').onclick = () => { invalidateScenario?.(); reset(); };
  find('add').onclick = () => {
    const row = addScene();
    edited();
    row.querySelector('input').focus();
  };
  draftButton.onclick = () => generateScenario(draftButton);
  if (screenplayButton) screenplayButton.onclick = () => generateScenario(screenplayButton, true);

  async function generateScenario(button, screenplay = false) {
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
    const label = button.textContent;
    button.textContent = screenplay ? '각본 생성 중…' : '시나리오 생성 중…';
    find('status').textContent = 'AI가 시나리오를 작성하고 있습니다…';
    render();
    let firstGeneratedRow;
    const payload = {title, summary, ...settings};
    trace(0, 'payload', payload);
    try {
      const path = screenplay ? '/api/shortform/console/scenario' : '/api/shortform/scenario';
      const result = await request(path, {
        method: 'POST',
        headers: {'content-type': 'application/json'},
        body: JSON.stringify(payload),
        ...(screenplay ? {referrer: location.origin + location.pathname, referrerPolicy: 'unsafe-url'} : {})
      });
      trace(0, 'response', result);
      const generated = result.scenes;
      if (!Array.isArray(generated) || generated.length < 3 || generated.length > 40) {
        throw new Error('시나리오 생성 응답의 씬 목록이 올바르지 않습니다. 다시 시도하세요.');
      }
      if (screenplay && (typeof result.markdown !== 'string' || !result.markdown.trim())) {
        throw new Error('각본 원문을 받지 못했습니다. 다시 시도하세요.');
      }
      invalidateScenario?.();
      scenes.replaceChildren();
      scenarioSessionId = result.sessionId;
      screenplaySettings = screenplay ? {duration: result.duration, aspect: result.aspect} : undefined;
      showScreenplay(screenplay ? result.markdown : '');
      [firstGeneratedRow] = scenarioEditorCards(generated,{title,summary}).map(scene => addScene(scene));
      find('status').textContent = '시나리오 카드 ' + generated.length + '개를 생성했습니다.' +
        (result.job_id ? ' · 작업 ' + result.job_id.slice(0, 8) : '');
    } catch (error) {
      trace(0, 'response', {error: error.message});
      find('status').textContent = error.message;
    } finally {
      busy = false;
      setPrevisBusy(false);
      button.textContent = label;
      render();
      firstGeneratedRow?.querySelector('input').focus();
    }
  }
  function savedSceneCards() {
    return assembleEditorCards(scenario().map((card,index) =>
      ({...card,title:card.title || '장면 '+(index+1)})));
  }

  async function updateDirections(rows, sceneIndexes) {
    if (!sceneIndexes.length) return;
    const payload = {...getWorkSettings(), ...(scenarioSessionId ? {sessionId:scenarioSessionId} : {}),
      title:find('title').value.trim(), summary:find('summary').value.trim(),
      scenes:savedSceneCards(), sceneIndexes};
    trace(0, 'payload', payload);
    const result = await request('/api/shortform/scenario/directions', {
      method:'POST', headers:{'content-type':'application/json'}, body:JSON.stringify(payload)
    });
    trace(0, 'response', result);
    if (result.scenes?.length !== rows.length ||
        sceneIndexes.some(index => !result.scenes[index]?.direction?.trim())) {
      throw new Error('요청한 씬의 연출을 받지 못했습니다. 다시 시도하세요.');
    }
    for (const index of sceneIndexes) {
      const row = rows[index];
      row.querySelector('.sf-direction').value = result.scenes[index].direction;
      row.dataset.manualDirection = '';
      row.dataset.stale = '';
      row.querySelector('summary').textContent = '씬 연출 및 시간 설정';
    }
    invalidateScenario?.();
  }

  async function generateDirections(target) {
    if (busy) return;
    if (!getWorkSettings().model) {
      find('status').textContent = '채팅 모델을 확인한 뒤 다시 시도하세요.';
      return;
    }
    const rows = sceneRows();
    const indexes = target ? [rows.indexOf(target)].filter(index => index >= 0)
      : rows.flatMap((row,index) => row.dataset.manualDirection && row.querySelector('.sf-direction').value.trim() ? [] : [index]);
    if (!indexes.length) {
      find('status').textContent = target ? '먼저 장면의 내용을 입력하세요.' : '직접 편집한 연출은 유지했습니다. 개별 씬에서 다시 생성할 수 있습니다.';
      return;
    }
    busy = true;
    setPrevisBusy(true);
    render();
    find('status').textContent = '씬 연출을 생성하고 있습니다…';
    try {
      await updateDirections(rows, indexes);
      for (const index of indexes) rows[index].querySelector('details').open = true;
      find('status').textContent = indexes.length+'개 씬의 연출을 갱신했습니다.';
    } catch (error) {
      find('status').textContent = error.message;
    } finally {
      busy = false;
      setPrevisBusy(false);
      render();
    }
  }

  directionsButton?.addEventListener('click', () => generateDirections());
  find('generate').onclick = async () => {
    if (busy) return;
    const title = find('title').value.trim();
    const summary = find('summary').value.trim();
    let savedCards = savedSceneCards();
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
      const rows = sceneRows();
      const missing = rows.flatMap((row,index) => {
        const direction = row.querySelector('.sf-direction');
        return direction && (!direction.value.trim() || (row.dataset.stale && !row.dataset.manualDirection)) ? [index] : [];
      });
      if (missing.length) {
        find('status').textContent = '필요한 씬 연출을 생성하고 있습니다…';
        await updateDirections(rows, missing);
        savedCards = savedSceneCards();
      }
      if (scenarioSessionId) {
        await request('/api/shortform/scenario/' + encodeURIComponent(scenarioSessionId), {
          method: 'PUT',
          headers: {'content-type': 'application/json'},
          body: JSON.stringify({title, summary, scenes: savedCards})
        });
      }
      const previsCards = savedCards.map((scene, index) => index === 0
        ? {...scene, prompt:stripScenarioBanner(scene.prompt,title,summary)} : scene);
      const transition = prepareScenario({prompt, sceneTitles, title, scenes:previsCards,
        sessionId: scenarioSessionId, screenplaySettings});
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
