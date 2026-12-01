export function initShortform({request, getWorkSettings, setPrevisBusy, prepareScenario}) {
  const find = id => document.getElementById('sf-' + id);
  const fields = find('fields');
  const scenes = find('scenes');
  const exchange = [{}];
  const step = 0;
  let busy = false;
  let scenarioSessionId = null;
  let promptEpoch = 0;

  async function loadPrompts() {
    if (!scenarioSessionId) return;
    const id = scenarioSessionId;
    const epoch = ++promptEpoch;
    find('prompts-refresh').disabled = true;
    find('prompts-status').textContent = '서버 저장본을 조회하고 있습니다…';
    try {
      const result = await request('/api/shortform/scenario/' + encodeURIComponent(id) + '/prompts');
      if (epoch !== promptEpoch || id !== scenarioSessionId) return;
      find('display-prompt').textContent = result.displayPrompt || '';
      find('production-prompt').textContent = result.scenario || result.scenarioProduction
        ? JSON.stringify(result.scenario || result.scenarioProduction, null, 2)
        : '재사용할 내부 설계가 없습니다. 화면에서 확정한 최종 시나리오를 기존 프리비즈 설계 단계에 전달합니다.';
      find('prompts-status').textContent = 'Session ' + id + ' · 서버 저장본 (미저장 편집 제외)' + (result.callAudit ? ' · 실제 API ' + result.callAudit.httpCalls + '회' : '') + (result.designValidity === 'invalidated_by_user_edit' ? ' · 사용자 최종 문장 적용, 이전 설계 재사용 안 함' : '');
    } catch (error) {
      if (epoch === promptEpoch) find('prompts-status').textContent = '저장본 조회 실패: ' + error.message;
    } finally {
      if (epoch === promptEpoch) find('prompts-refresh').disabled = !scenarioSessionId;
    }
  }
  find('prompts-refresh').onclick = loadPrompts;

  function scenario() {
    return [...scenes.children].map(row => {
      const title = row.querySelector('input').value.trim();
      const prompt = row.querySelector('textarea').value.trim();
      return {title, prompt};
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
    find('generate').disabled = busy || !content.length;
    fields.disabled = busy;
    find('reset').disabled = busy;
    renderExchange();
    [...scenes.children].forEach((row, index, rows) => {
      const number = index + 1;
      row.querySelector('.sf-index').textContent = number;
      row.querySelector('input').setAttribute('aria-label', '장면 ' + number + ' 제목');
      row.querySelector('textarea').setAttribute('aria-label', '장면 ' + number + ' 내용');
      const text = row.querySelector('textarea');
      text.style.height = 'auto';
      text.style.height = Math.max(110, Math.min(420, text.scrollHeight)) + 'px';
      row.querySelector('.sf-remove').setAttribute('aria-label', '장면 ' + number + ' 삭제');
      const [up, down] = row.querySelectorAll('[data-move]');
      up.disabled = index === 0;
      down.disabled = index === rows.length - 1;
      up.setAttribute('aria-label', '장면 ' + number + ' 위로 이동');
      down.setAttribute('aria-label', '장면 ' + number + ' 아래로 이동');
    });
  }

  function edited() {
    if (scenarioSessionId) find('prompts-status').textContent = '편집 중입니다. 영상 생성하기를 누르면 최종 문장이 저장되며, 충돌하는 이전 설계는 재사용하지 않습니다.';
    render();
  }

  function addScene({title = '', prompt = ''} = {}) {
    const row = find('scene').content.firstElementChild.cloneNode(true);
    row.querySelector('input').value = title;
    const promptField = row.querySelector('textarea');
    promptField.value = prompt;
    promptField.setSelectionRange(0, 0);
    row.querySelector('.sf-remove').onclick = () => {
      row.remove();
      if (!scenes.children.length) addScene();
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
    scenes.append(row);
    return row;
  }

  function reset() {
    ++promptEpoch;
    scenarioSessionId = null;
    find('prompts-refresh').disabled = true;
    find('prompts-status').textContent = '시나리오 생성 후 확인할 수 있습니다.';
    find('display-prompt').textContent = '';
    find('production-prompt').textContent = '';
    exchange[0] = {};
    find('status').textContent = '';
    renderExchange();
    find('title').value = '';
    find('summary').value = '';
    find('common').textContent = '';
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
    ++promptEpoch;
    scenarioSessionId = null;
    find('prompts-refresh').disabled = true;
    find('display-prompt').textContent = '';
    find('production-prompt').textContent = '';
    find('prompts-status').textContent = '새 시나리오 생성 중입니다.';
    try {
      const result = await request('/api/shortform/scenario', {
        method: 'POST',
        headers: {'content-type': 'application/json'},
        body: JSON.stringify(payload)
      });
      trace(0, 'response', result);
      const generated = result.scenes;
      if (!Array.isArray(generated) || ![3, 4].includes(generated.length)) {
        throw new Error('AI가 완성된 씬 3~4개를 반환하지 않았습니다. 다시 시도하세요.');
      }
      scenes.replaceChildren();
      find('title').value = result.title || title;
      find('summary').value = result.summary || summary;
      find('common').textContent = result.common || '';
      scenarioSessionId = result.sessionId;
      await loadPrompts();
      [firstGeneratedRow] = generated.map(scene => addScene(scene));
      find('status').textContent = '상세 시나리오 ' + generated.length + '개를 생성했습니다. 같은 JSON에서 화면 내용을 구성했습니다.';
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
    const common = find('common').textContent.trim();
    const cards = scenario();
    const sceneTitles = cards.map((scene, index) => scene.title || '장면 ' + (index + 1));
    const directions = cards.map((scene, index) =>
      (index + 1) + '. ' + [sceneTitles[index], scene.prompt].filter(Boolean).join('\n')).join('\n\n');
    let displayPrompt = ['아래 장면 순서대로 숏폼 프리비즈를 만들어 주세요.',
      title && '제목: ' + title, summary && '개요: ' + summary, common && '공통 연출:\n' + common, directions].filter(Boolean).join('\n\n');
    if (displayPrompt.length > 8000) {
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
        const saved = await request('/api/shortform/scenario/' + encodeURIComponent(scenarioSessionId), {
          method: 'PUT',
          headers: {'content-type': 'application/json'},
          body: JSON.stringify({title, summary, common, scenes: cards.map((scene, index) => ({title: sceneTitles[index], prompt: scene.prompt}))})
        });
        displayPrompt = saved.displayPrompt || displayPrompt;
        await loadPrompts();
      }
      const transition = prepareScenario({displayPrompt, sceneTitles, sessionId: scenarioSessionId});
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
