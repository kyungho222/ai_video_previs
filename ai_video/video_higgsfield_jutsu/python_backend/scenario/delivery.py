"""Preserve final-video direction when handing off saved scenario context."""
import json
from copy import deepcopy


SCENARIO_DETAILS_PREFIX='\n\n서버 저장 시나리오의 최종 영상 연출 · 최신 사용자 요청과 수정된 카드를 우선 적용:\n'


def _final_details_only(details):
    result=deepcopy(details)
    for name in ('continuity','relations','initialStates','changes'):result.pop(name,None)
    if isinstance(result.get('executionObjectIds'),dict):
        result['executionObjectIds']={k:v for k,v in result['executionObjectIds'].items() if k!=v}
    return result


def compact_scenario_delivery(text):
    """Migrate serialized old checkpoints using their own saved semantic data."""
    start=text.find(SCENARIO_DETAILS_PREFIX)
    if start<0:return text
    begin=start+len(SCENARIO_DETAILS_PREFIX)
    try:details,end=json.JSONDecoder().raw_decode(text[begin:])
    except (ValueError,TypeError):return text
    if not isinstance(details,dict) or 'finalDetails' not in details:return text
    final=_final_details_only(details)
    return text[:begin]+json.dumps(final,ensure_ascii=False,separators=(',',':'))+text[begin+end:]


def scenario_video_details(context, *, include_execution=True):
    """Carry final-only direction forward without asking another model to recover it."""
    if not context:
        return ''
    plan = context.get('effectivePlan') or context.get('plan') or {}
    details = {'finalDetails': plan.get('finalDetails') or [],
               'executionObjectIds': context.get('executionObjectIds') or {},
               'dialogue': [{'sceneId': row.get('sceneId'), 'dialogue': row['dialogue']}
                            for row in plan.get('segments', []) if row.get('dialogue')],
               'requirements': plan.get('requirements') or [],
               'continuity': plan.get('continuity') or [],
               'relations': plan.get('relations') or [],
               'initialStates': [{'id': row.get('id'), 'assetRefs': row.get('assetRefs'), 'state': row.get('initialState')} for row in plan.get('objects') or []],
               'changes': [{'segment': row.get('id'), 'sceneId': row.get('sceneId'), 'stateChanges': row.get('stateChanges')} for row in plan.get('segments') or [] if row.get('stateChanges')]}
    details['sceneDirection'] = [{key: row.get(key) for key in ('sceneId','intent','emotions','sound','continuity')}
                                for row in plan.get('segments') or []]
    if not include_execution:
        # Measured execution/state has a single owner: execution_contract.
        # Original semantic records remain in the job, not a second model brief.
        details=_final_details_only(details)
    if not any(details.values()):
        return ''
    if context.get('displayOverrides'):
        details['displayOverrides'] = context['displayOverrides']
    return SCENARIO_DETAILS_PREFIX + json.dumps(details, ensure_ascii=False, separators=(',', ':'))
