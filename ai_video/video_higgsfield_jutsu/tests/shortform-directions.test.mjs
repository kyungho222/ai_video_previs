import test from 'node:test';
import assert from 'node:assert/strict';
import {assembleEditorCards, scenarioPrompt} from '../public/shortform.js';

test('keeps approved direction separate and scopes explicit timing to its scene', () => {
  const cards = assembleEditorCards([
    {title:'Arrival', prompt:'She arrives.', direction:'Hold the wide shot.', timing:'1~3초'},
    {title:'Departure', prompt:'She leaves.'}
  ]);
  assert.equal(cards[0].direction, 'Hold the wide shot.');
  assert.match(cards[0].prompt, /시간: 1~3초/);
  assert.doesNotMatch(cards[1].prompt, /시간/);
  assert.doesNotMatch(scenarioPrompt({title:'Trip', summary:'', cards}), /wide shot/);
});

test('프리비즈 미리보기에는 개요 없이 제목과 씬을 표시한다', () => {
  const prompt = scenarioPrompt({title:'인사', summary:'개요 전용 내용', cards:[
    {title:'시작', prompt:'# 인사\n\n개요: 개요 전용 내용\n\n## 씬 1. 시작\n인사한다.'}
  ]});
  assert.doesNotMatch(prompt, /개요 전용 내용/);
  assert.match(prompt, /# 인사\n\n## 씬 1\. 시작\n인사한다\./);
});
