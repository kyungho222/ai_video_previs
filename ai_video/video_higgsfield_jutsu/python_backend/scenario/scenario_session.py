"""Scenario context for previs, with compatible storage and delivery exports."""

import json
import hashlib
from copy import deepcopy

# Existing import paths remain valid; implementations have one owner.
from .repository import ScenarioSessions
from .delivery import SCENARIO_DETAILS_PREFIX, compact_scenario_delivery, scenario_video_details

DISPLAY_INTRO = '아래 장면 순서대로 숏폼 프리비즈를 만들어 주세요.'


def scenario_source_hash(record):
    source = {key: record.get(key) for key in ('title', 'summary', 'scenes')}
    if 'common' in record:
        source['common'] = record['common']
    return hashlib.sha256(json.dumps(source, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()


def scenario_prompt(record):
    """Readable presentation text, never the internal design representation."""
    sections = [
        DISPLAY_INTRO,
        "제목: " + record["title"],
        "개요: " + record["summary"],
    ]
    if record.get('common', '').strip():
        sections.append('공통 연출:\n' + record['common'].strip())
    sections.extend(
        f"{index}. {scene['title']}\n{scene['prompt']}"
        for index, scene in enumerate(record["scenes"], 1)
    )
    return "\n\n".join(sections)


def scenario_model_history(history, display_prompt):
    """Remove application-generated presentation copies, retaining actual edits."""
    result = []
    for item in history:
        content = item.get('content')
        if item.get('role') == 'user' and isinstance(content, str):
            if content == display_prompt:
                continue
            if content.startswith(DISPLAY_INTRO + '\n\n'):
                _, marker, addition = content.partition('\n\n추가 요청사항:\n')
                if not marker or not addition.strip():
                    continue
                item = {**item, 'content': addition.strip()}
        result.append(item)
    return result


def scenario_production_context(record):
    """Server-owned semantic design; edited cards override the original draft."""
    if not isinstance(record.get('productionPlan'), dict):
        return None
    if record.get('designValidity') == 'invalidated_by_user_edit':
        return None
    if record.get('designSourceHash') and record['designSourceHash'] != scenario_source_hash(record):
        return None
    scenes = record.get('scenes') or []
    original = record.get('generatedScenes', scenes)
    if scenes != original:
        # Also reject stale designs in sessions written before edit invalidation.
        return None
    return {'source': {'title': record.get('title'), 'summary': record.get('summary')},
            'plan': deepcopy(record['productionPlan']),
            'displayBaseline': deepcopy(original),
            'displayOverrides': deepcopy(scenes) if scenes != original else [],
            'priority': '최신 사용자 요청과 displayOverrides를 내부 초안보다 우선한다. 수정된 카드의 행동·대사·연출과 충돌하는 초안은 적용하지 않는다. 미수정 상태와 객체 ID는 유지한다.'}


