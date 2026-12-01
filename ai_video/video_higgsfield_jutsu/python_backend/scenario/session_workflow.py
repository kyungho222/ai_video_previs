"""Pure scenario record transitions and public projections; no HTTP or AI calls."""
from copy import deepcopy

from .scenario_document import update_document
from .scenario_session import scenario_prompt, scenario_production_context, scenario_source_hash


class ScenarioInputError(ValueError):
    """An invalid outline or edit, distinct from repository decoding/ID errors."""


def validate_outline(body):
    if not isinstance(body, dict):
        raise ScenarioInputError('제목과 내용을 입력하세요.')
    title, summary = body.get('title'), body.get('summary')
    if (not isinstance(title, str) or not 1 <= len(title.strip()) <= 120
            or not isinstance(summary, str) or not 1 <= len(summary.strip()) <= 4000):
        raise ScenarioInputError('제목은 1~120자, 내용은 1~4000자로 입력하세요.')
    return title.strip(), summary.strip()


def create_record(result, body, *, model, job_id, usage_fields):
    title, summary = validate_outline(body)
    record = deepcopy({
        'job_id': job_id, **usage_fields,
        'title': result.get('title', title), 'summary': result.get('summary', summary),
        'common': result.get('common', ''), 'scenario': result.get('scenario'),
        'scenes': result['scenes'], 'generatedScenes': result['scenes'],
        'productionPlan': result.get('productionPlan'), 'rawScenario': result.get('rawScenario'),
        'normalization': result.get('normalization'), 'admission': result.get('admission'),
        'aiExchanges': result.get('aiExchanges', []), 'callAudit': result.get('callAudit'),
        'designValidity': 'scenario_only' if result.get('scenario') is not None else 'matches_final_scenario',
        'settings': {'model': model, 'db_name': body.get('db_name', ''),
                     'chatbotid': body.get('chatbotid', '')},
    })
    record['designSourceHash'] = scenario_source_hash(record)
    return record


def _prompt_mode(record, context):
    if record.get('scenario') is not None:
        return 'scenario'
    return 'separated' if context is not None else 'legacy_display'


def generation_result(result, record, session_id):
    public = {key: value for key, value in result.items()
              if key not in ('productionPlan', 'rawScenario', 'normalization', 'admission')}
    return {**public, 'sessionId': session_id, 'displayPrompt': scenario_prompt(record),
            'promptMode': _prompt_mode(record, record.get('productionPlan')), 'job_id': record['job_id']}


def prompt_view(record, session_id):
    context = scenario_production_context(record)
    return {'sessionId': session_id, 'displayPrompt': scenario_prompt(record),
            'scenarioProduction': context, 'scenario': record.get('scenario'),
            'promptMode': _prompt_mode(record, context), 'designValidity': record.get('designValidity'),
            'callAudit': record.get('callAudit'), 'aiExchanges': record.get('aiExchanges', [])}


def edit_record(record, body):
    """Return a validated copy; an invalid edit cannot partly modify the source."""
    scenes = body.get('scenes') if isinstance(body, dict) else None
    if not isinstance(scenes, list) or not 1 <= len(scenes) <= 40 or not all(
        isinstance(scene, dict) and isinstance(scene.get('title'), str)
        and 1 <= len(scene['title'].strip()) <= 120
        and isinstance(scene.get('prompt'), str) and 1 <= len(scene['prompt'].strip()) <= 8000
        for scene in scenes
    ):
        raise ScenarioInputError('시나리오 씬 목록을 확인하세요.')
    updated = deepcopy(record)
    updated['scenes'] = [{'title': row['title'].strip(), 'prompt': row['prompt'].strip()} for row in scenes]
    for key, limit in (('title', 120), ('summary', 4000)):
        if key in body:
            value = body[key]
            if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit:
                raise ScenarioInputError('제목과 내용을 확인하세요.')
            updated[key] = value.strip()
    if 'common' in body:
        if not isinstance(body['common'], str) or len(body['common']) > 8000:
            raise ScenarioInputError('공통 연출은 8,000자 이내로 입력하세요.')
        updated['common'] = body['common'].strip()
    changed = updated['scenes'] != record['scenes'] or any(
        updated.get(key, '') != record.get(key, '') for key in ('title', 'summary', 'common'))
    if changed:
        updated['productionPlan'] = None
        updated['designValidity'] = 'invalidated_by_user_edit'
    update_document(updated)
    return updated
