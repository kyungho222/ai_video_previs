export function initUsageHistory({request, apiUrl, openHistoryJob, storageScope = '', allowVideoFilter = false}) {
  const records = document.getElementById('usage-history-records');
  const status = document.getElementById('usage-history-status');
  const refresh = document.getElementById('usage-history-refresh');
  const more = document.getElementById('usage-history-more');
  let loading = false;
  let deleting = false;
  let nextOffset = null;
  let showHidden = false;
  const withoutVideo = document.createElement('input');
  withoutVideo.type = 'checkbox';
  const batchStorageKey = 'usageHistory.deletionBatches' + (storageScope ? ':' + storageScope : '');
  let deletionBatches = new Map();
  try {
    deletionBatches = new Map(JSON.parse(sessionStorage.getItem(batchStorageKey) || '[]'));
  } catch {}
  let deletionPoll;
  const hiddenView = document.createElement('button');
  hiddenView.type = 'button';
  hiddenView.textContent = '숨긴 기록 보기';
  hiddenView.setAttribute('aria-pressed', 'false');
  refresh.after(hiddenView);
  status.setAttribute('role', 'status');
  const selectAll = document.createElement('input');
  selectAll.type = 'checkbox';
  const selectLabel = document.createElement('label');
  selectLabel.append(selectAll, document.createTextNode(' 표시된 기록 전체 선택'));
  const bulkDelete = document.createElement('button');
  bulkDelete.type = 'button';
  bulkDelete.disabled = true;
  bulkDelete.textContent = '선택 삭제';
  const deleteVideos = document.createElement('button');
  deleteVideos.type = 'button';
  hiddenView.after(selectLabel, bulkDelete, deleteVideos);
  if (allowVideoFilter) {
    const videoFilter = document.createElement('label');
    videoFilter.append(withoutVideo, document.createTextNode(' 완성 영상 없는 기록만'));
    hiddenView.after(videoFilter);
  }

  const productionSearch = document.createElement('form');
  const productionInput = document.createElement('input');
  productionInput.required = true;
  productionInput.placeholder = '제작 Job ID';
  productionInput.setAttribute('aria-label', '제작 Job ID');
  const productionButton = document.createElement('button');
  productionButton.textContent = '제작 기록 조회';
  productionButton.type = 'submit';
  const productionResult = document.createElement('div');
  productionResult.setAttribute('aria-live', 'polite');
  productionSearch.append(productionInput, productionButton);
  records.before(productionSearch, productionResult);
  productionSearch.addEventListener('submit', async event => {
    event.preventDefault();
    const jobId = productionInput.value.trim().toLowerCase();
    if (!jobId) return;
    productionButton.disabled = true;
    productionResult.textContent = '제작 기록 조회 중…';
    try {
      const data = await request('/api/usage-history/production/' + encodeURIComponent(jobId));
      renderProduction(productionResult, data);
    } catch (error) {
      productionResult.textContent = error.message;
    } finally {
      productionButton.disabled = false;
    }
  });

  function renderProduction(content, data) {
    content.replaceChildren();
    const tokens = count => count == null ? '토큰 미확인' : count.toLocaleString() + ' 토큰';
    content.append(element('p', '전체 ' + tokens(data.totalTokens)));
    if (data.scenario) content.append(element('p', '시나리오 · ' + data.scenario.title + ' · ' + tokens(data.scenario.totalTokens)));
    const list = element('ul');
    for (const row of [...data.previs.map(x => ({...x, label: '프리비즈 v' + (x.version ?? '?'), url:x.media[0]?.url})),
                       ...data.videos.map(x => ({...x, label: '영상 · ' + (x.model || x.id), url:x.videoUrl}))]) {
      const text = row.label + ' · ' + (stateLabels[row.state] || row.state) + ' · ' + tokens(row.totalTokens);
      const li = element('li');
      if (row.url) {
        const link = element('a', text);
        link.href = row.url;
        li.append(link);
      } else li.textContent = text;
      if (row.completionLog?.logId) li.append(' · 완료 로그 ' + row.completionLog.logId);
      list.append(li);
    }
    content.append(list);
  }

  function videoSelections() {
    return [...records.querySelectorAll('input[data-history-video]')];
  }

  function selections() {
    return [...records.querySelectorAll('input[data-history-job]')];
  }

  function updateSelection() {
    withoutVideo.disabled = deleting || loading;
    const inputs = selections();
    const pending = new Set([...deletionBatches.values()].flat());
    for (const input of inputs) {
      input.disabled = pending.has(input.dataset.historyJob);
      if (input.disabled) input.checked = false;
      const button = input.closest('article').querySelector('button[data-history-delete]');
      button.textContent = input.disabled ? '삭제 처리 대기 중…' : '기록 삭제';
      button.disabled = deleting || input.disabled;
    }
    const available = inputs.filter(input => !input.disabled);
    const count = available.filter(input => input.checked).length;
    selectAll.checked = available.length > 0 && count === available.length;
    selectAll.indeterminate = count > 0 && count < available.length;
    selectAll.disabled = deleting || loading || available.length === 0;
    bulkDelete.disabled = deleting || loading || count === 0;
    bulkDelete.textContent = deleting ? '삭제 요청 중…' : count ? '선택 삭제 (' + count + ')' : '선택 삭제';
    const videos = videoSelections();
    for (const input of videos) {
      const recordJobId = input.closest('article').querySelector('[data-history-job]').dataset.historyJob;
      const recordDeleting = pending.has(recordJobId);
      input.disabled = deleting || loading || recordDeleting;
      if (recordDeleting) input.checked = false;
    }
    const videoCount = videos.filter(input => input.checked && !input.disabled).length;
    deleteVideos.disabled = videoCount === 0;
    deleteVideos.textContent = videoCount ? '선택 영상 삭제 (' + videoCount + ')' : '선택 영상 삭제';
  }

  selectAll.addEventListener('change', () => {
    for (const input of selections()) if (!input.disabled) input.checked = selectAll.checked;
    updateSelection();
  });

  function saveDeletionBatches() {
    try { sessionStorage.setItem(batchStorageKey, JSON.stringify([...deletionBatches])); } catch {}
  }

  function scheduleDeletionPoll(delayMs = 2000) {
    if (!deletionPoll && deletionBatches.size) deletionPoll = setTimeout(pollDeletions, delayMs);
  }

  async function pollDeletions() {
    let completed = 0;
    let removed = 0;
    const errors = [];
    if (!loading) {
      for (const [id, jobIds] of [...deletionBatches]) {
        try {
          const batch = await request('/api/usage-history/deletion-batches/' + encodeURIComponent(id));
          if (loading) break;
          if (batch.state === 'queued') continue;
          deletionBatches.delete(id);
          if (batch.state === 'completed') {
            completed += jobIds.length;
            const removedIds = new Set(jobIds);
            for (const input of selections()) {
              if (!removedIds.has(input.dataset.historyJob)) continue;
              const article = input.closest('article');
              for (const player of article.querySelectorAll('video')) player.pause();
              article.remove();
              removed++;
            }
          } else {
            errors.push(jobIds.length + '개 기록 · ' + batch.detail);
          }
        } catch (error) {
          if (error.status === 404) deletionBatches.delete(id);
          errors.push('삭제 상태를 확인하지 못했습니다. ' + error.message);
        }
      }
    }
    if (nextOffset !== null) nextOffset = Math.max(0, nextOffset - removed);
    saveDeletionBatches();
    updateSelection();
    if (completed || errors.length) {
      status.textContent = [completed ? completed + '개 기록 삭제 완료' : '', ...errors].filter(Boolean).join(' · ');
    }
    deletionPoll = undefined;
    scheduleDeletionPoll(30000);
  }

  async function submitDeletion(inputs) {
    if (deleting || loading) return;
    deleting = true;
    updateSelection();
    try {
      const jobIds = inputs.map(input => input.dataset.historyJob);
      for (const input of inputs) {
        for (const player of input.closest('article').querySelectorAll('video')) player.pause();
      }
      const batch = await request('/api/usage-history/deletion-batches', {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({jobIds})
      });
      deletionBatches.set(batch.batchId, batch.jobIds);
      saveDeletionBatches();
      scheduleDeletionPoll();
      status.textContent = batch.jobIds.length + '개 기록 삭제 요청 접수 · 서버에서 배치 처리 중';
    } catch (error) {
      status.textContent = '삭제 요청을 접수하지 못했습니다. ' + error.message;
    } finally {
      deleting = false;
      updateSelection();
    }
  }

  bulkDelete.addEventListener('click', () => {
    const selected = selections().filter(input => input.checked && !input.disabled);
    if (!selected.length || !window.confirm('선택한 ' + selected.length + '개 사용기록과 응답 JSON을 삭제할까요?\n연결된 영상·이미지 원본과 웹 공개용 사본도 삭제됩니다. 다른 기록에서 공유하는 파일은 유지됩니다.')) return;
    void submitDeletion(selected);
  });
  deleteVideos.addEventListener('click', async () => {
    const selected = videoSelections().filter(input => input.checked && !input.disabled);
    if (!selected.length || !window.confirm('선택한 생성 영상 ' + selected.length + '개를 삭제할까요?')) return;
    deleting = true;
    updateSelection();
    try {
      for (const input of selected) input.closest('.usage-history-video').querySelector('video')?.pause();
      const {deletedIds, failures} = await request('/api/usage-history/videos/delete', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({jobIds: selected.map(input => input.dataset.historyVideo)})
      });
      const removed = new Set(deletedIds);
      for (const input of selected) {
        if (!removed.has(input.dataset.historyVideo)) continue;
        const entry = input.closest('.usage-history-video');
        const section = entry.parentElement;
        entry.remove();
        if (!section.querySelector('.usage-history-video')) {
          section.append(element('p', '완료된 생성 영상이 없습니다.'));
        }
      }
      const messages = [];
      if (removed.size) messages.push(removed.size + '개 영상 삭제 완료');
      if (failures.length) messages.push(failures.length + '개 삭제 실패 · ' + failures[0].detail);
      status.textContent = messages.join(' · ');
    } catch (error) {
      status.textContent = '영상을 삭제하지 못했습니다. ' + error.message;
    } finally {
      deleting = false;
      updateSelection();
    }
  });
  updateSelection();
  scheduleDeletionPoll();
  const stateLabels = {completed:'완료', failed:'실패', running:'진행 중', preparing:'준비 중',
    queued:'대기', submitting:'요청 중', downloading:'저장 중', archived:'보관 기록'};

  function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function video(url, label) {
    const player = document.createElement('video');
    player.controls = true;
    player.preload = 'none';
    player.src = apiUrl(url);
    player.setAttribute('aria-label', label);
    return player;
  }

  function card(item) {
    const displayId = item.job_id || item.jobId;
    const article = element('article', undefined, 'usage-history-record');
    const heading = element('div', undefined, 'usage-history-heading');
    const selection = document.createElement('input');
    selection.type = 'checkbox';
    selection.dataset.historyJob = item.jobId;
    selection.setAttribute('aria-label', 'Job ' + displayId + ' 선택');
    selection.addEventListener('change', updateSelection);
    heading.append(selection, element('h2', 'Job ' + displayId));
    const date = new Date(item.createdAt * 1000).toLocaleString('ko-KR', {timeZone: 'Asia/Seoul'});
    const completion = item.state === 'completed' ?
      ({incomplete:'미완성 · 파일 저장됨',unverified:'파일 저장됨 · 연출 미검증'}[item.completionStatus]) : null;
    heading.append(element('span', date + ' · ' + (completion || stateLabels[item.state] || item.state)));
    if (openHistoryJob) {
      const open = element('button','프리비즈 탭에서 불러오기');
      open.type = 'button';
      open.onclick = () => Promise.resolve(openHistoryJob(item)).catch(error => { status.textContent = error.message; });
      heading.append(open);
    }
    if (item.job_id) {
      const production = element('details');
      production.append(element('summary', '제작 기록'));
      const content = element('div');
      production.append(content);
      production.addEventListener('toggle', async () => {
        if (!production.open || production.dataset.loaded) return;
        production.dataset.loaded = 'loading';
        content.textContent = '제작 기록 조회 중…';
        try {
          const data = await request('/api/usage-history/production/' + encodeURIComponent(item.job_id));
          renderProduction(content, data);
          production.dataset.loaded = 'true';
        } catch (error) {
          delete production.dataset.loaded;
          content.textContent = error.message;
        }
      });
      heading.append(production);
    }
    const grid = element('div', undefined, 'usage-history-grid');
    const previs = element('section', undefined, 'usage-history-previs');
    previs.append(element('h3', '프리비즈'));
    const memberId = [item.usageMemberId, item.workSettings?.mb_id]
      .find(value => typeof value === 'string' && value.trim());
    if (memberId) previs.append(element('p', 'mb_id ' + memberId.trim()));
    if (item.previs.length) {
      for (const media of item.previs) previs.append(video(media.url, '프리비즈 ' + displayId));
    } else {
      previs.append(element('p', item.state === 'running' ? '생성 중입니다.' : '보관된 영상 파일이 없습니다.'));
    }
    const noteForm = element('form', undefined, 'usage-history-note');
    const noteLabel = element('label', '메모');
    const noteInput = document.createElement('input');
    noteInput.type = 'text';
    noteInput.maxLength = 500;
    noteInput.id = 'history-note-' + item.jobId;
    noteInput.value = item.note || '';
    noteInput.placeholder = '이 작업에 대한 한 줄 메모';
    noteLabel.htmlFor = noteInput.id;
    const noteSave = element('button', '저장');
    noteSave.type = 'submit';
    const noteStatus = element('span');
    noteStatus.setAttribute('role', 'status');
    noteInput.addEventListener('input', () => { noteStatus.textContent = '저장되지 않은 변경'; });
    noteForm.addEventListener('submit', async event => {
      event.preventDefault();
      if (noteSave.disabled) return;
      noteSave.disabled = true;
      noteInput.disabled = true;
      noteStatus.textContent = '저장 중…';
      try {
        const data = await request('/api/usage-history/' + encodeURIComponent(item.jobId) + '/note', {
          method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({note:noteInput.value})
        });
        item.note = data.note;
        noteInput.value = data.note;
        noteStatus.textContent = '메모 저장 완료';
      } catch (error) {
        noteStatus.textContent = '저장하지 못했습니다. ' + error.message;
      } finally {
        noteSave.disabled = false;
        noteInput.disabled = false;
      }
    });
    noteForm.append(noteLabel, noteInput, noteSave, noteStatus);
    previs.append(noteForm);
    const prompts = element('section', undefined, 'usage-history-prompts');
    prompts.append(element('h3', '채팅 프롬프트'));
    prompts.append(element('pre', item.request || item.scenePrompt || '저장된 프롬프트가 없습니다.'));
    const applied = item.appliedPrompt || item.scenePrompt;
    if (applied && applied !== (item.request || item.scenePrompt)) {
      prompts.append(element('h4', '적용된 장면 프롬프트'), element('pre', applied));
    }
    const generated = element('section', undefined, 'usage-history-generated');
    generated.append(element('h3', '생성 영상'));
    const completedVideos = item.videos.filter(job => job.state === 'completed');
    if (!completedVideos.length) generated.append(element('p', '완료된 생성 영상이 없습니다.'));
    for (const job of completedVideos) {
      const entry = element('div', undefined, 'usage-history-video');
      const label = element('label', undefined, 'usage-history-video-id');
      const checkbox = document.createElement('input');
      checkbox.type = 'checkbox';
      const videoDisplayId = job.job_id || displayId;
      checkbox.dataset.historyVideo = job.id;
      checkbox.setAttribute('aria-label', '생성 영상 Job ' + videoDisplayId + ' 선택');
      checkbox.addEventListener('change', updateSelection);
      label.append(checkbox, document.createTextNode(' 영상 Job ' + videoDisplayId));
      entry.append(label, element('p', stateLabels[job.state] || job.state));
      if (job.videoUrl) {
        entry.append(video(job.videoUrl, '생성 영상 ' + videoDisplayId));
        if (job.expiresAt === null) entry.append(element('small', '영구 보관'));
      } else {
        entry.append(element('p', '영상 보관기간이 만료됐거나 파일이 없습니다.'));
      }
      generated.append(entry);
    }
    grid.append(previs, prompts, generated);
    const detailsButton = element('button', '응답 JSON 보기');
    detailsButton.type = 'button';
    detailsButton.setAttribute('aria-expanded', 'false');
    const json = element('pre', '', 'usage-history-json');
    json.id = 'history-json-' + item.jobId;
    json.hidden = true;
    detailsButton.setAttribute('aria-controls', json.id);
    detailsButton.addEventListener('click', async () => {
      if (!json.hidden) {
        json.hidden = true;
        detailsButton.setAttribute('aria-expanded', 'false');
        detailsButton.textContent = '응답 JSON 보기';
        return;
      }
      detailsButton.disabled = true;
      detailsButton.textContent = 'JSON 조회 중…';
      try {
        const data = await request('/api/usage-history/' + encodeURIComponent(item.jobId));
        json.textContent = JSON.stringify(data, null, 2);
        json.hidden = false;
        detailsButton.setAttribute('aria-expanded', 'true');
        detailsButton.textContent = '응답 JSON 닫기';
      } catch (error) {
        status.textContent = '응답 JSON을 불러오지 못했습니다. ' + error.message;
        detailsButton.textContent = '응답 JSON 다시 보기';
      } finally {
        detailsButton.disabled = false;
      }
    });
    const deleteButton = element('button', '기록 삭제');
    deleteButton.type = 'button';
    deleteButton.dataset.historyDelete = '';
    deleteButton.setAttribute('aria-label', 'Job ' + displayId + ' 기록 삭제');
    deleteButton.addEventListener('click', () => {
      if (!window.confirm('Job ' + displayId + '의 사용기록과 응답 JSON을 삭제할까요?\n연결된 영상·이미지 원본과 웹 공개용 사본도 삭제됩니다. 다른 기록에서 공유하는 파일은 유지됩니다.')) return;
      void submitDeletion([selection]);
    });
    const hideButton = element('button', item.hidden ? '숨기기 해제' : '숨기기');
    hideButton.type = 'button';
    hideButton.setAttribute('aria-label', 'Job ' + displayId + (item.hidden ? ' 숨기기 해제' : ' 숨기기'));
    hideButton.addEventListener('click', async () => {
      hideButton.disabled = true;
      try {
        await request('/api/usage-history/' + encodeURIComponent(item.jobId) + '/visibility', {
          method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({hidden:!item.hidden})
        });
        for (const player of article.querySelectorAll('video')) player.pause();
        article.remove();
        updateSelection();
        if (nextOffset !== null) nextOffset = Math.max(0, nextOffset - 1);
        status.textContent = item.hidden ? '기록을 다시 표시했습니다.' : '기록을 숨겼습니다. 숨긴 기록 보기에서 확인할 수 있습니다.';
      } catch (error) {
        status.textContent = '기록 표시 상태를 변경하지 못했습니다. ' + error.message;
      } finally {
        hideButton.disabled = false;
        updateSelection();
      }
    });
    article.append(heading, grid, detailsButton, hideButton, deleteButton, json);
    return article;
  }

  async function load(reset) {
    if (loading || deleting) return;
    loading = true;
    updateSelection();
    refresh.disabled = true;
    hiddenView.disabled = true;
    more.disabled = true;
    status.textContent = '사용기록을 불러오는 중…';
    try {
      const params = new URLSearchParams({offset: reset ? 0 : nextOffset, limit: 20, hidden: showHidden});
      if (withoutVideo.checked) params.set('without_completed_video', 'true');
      const data = await request('/api/usage-history?' + params);
      if (reset) records.replaceChildren();
      for (const item of data.items) records.append(card(item));
      nextOffset = data.nextOffset;
      more.hidden = nextOffset === null;
      status.textContent = records.children.length ? records.children.length + '개 기록' :
        withoutVideo.checked ? '완성 영상 없는 기록이 없습니다.' :
        showHidden ? '숨긴 기록이 없습니다.' : '표시할 사용기록이 없습니다.';
    } catch (error) {
      status.textContent = '사용기록을 불러오지 못했습니다. ' + error.message;
    } finally {
      loading = false;
      refresh.disabled = false;
      hiddenView.disabled = false;
      more.disabled = false;
      updateSelection();
    }
  }

  refresh.addEventListener('click', () => void load(true));
  withoutVideo.addEventListener('change', () => {
    records.replaceChildren();
    nextOffset = null;
    more.hidden = true;
    void load(true);
  });
  hiddenView.addEventListener('click', () => {
    showHidden = !showHidden;
    hiddenView.textContent = showHidden ? '일반 기록 보기' : '숨긴 기록 보기';
    hiddenView.setAttribute('aria-pressed', String(showHidden));
    void load(true);
  });
  more.addEventListener('click', () => void load(false));
  return () => void load(true);
}
