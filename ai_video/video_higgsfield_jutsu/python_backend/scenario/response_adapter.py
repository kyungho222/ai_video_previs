"""Model-independent contract, admission and normalization of scenario responses."""
import json

from ai_video.video_higgsfield_jutsu.python_backend.safety.prompt_filter import (
    admission_object, model_object, check_local_terms, PromptFilterError, presentation_rules,
)
from ai_video.video_higgsfield_jutsu.python_backend.safety.scenario_admission import admission_body
from .scenario_document import SCENARIO_SCHEMA, normalize_document, project_scenes


ADMISSION_SCHEMA = admission_body('', '')['text']['format']['schema']
SCENARIO_FORMAT = {
    'type': 'json_schema', 'name': 'shortform_scenario', 'strict': True,
    'schema': {'type': 'object', 'additionalProperties': False,
               'properties': {'admission': ADMISSION_SCHEMA, 'scenario': SCENARIO_SCHEMA},
               'required': ['admission', 'scenario']},
}


def check_admission(value):
    try:
        response = {'output': [{'content': [{'type': 'output_text', 'text': json.dumps(value)}]}]}
        decision = admission_object(response, 'scene_admission')
    except (ValueError, TypeError, KeyError, AttributeError):
        raise PromptFilterError(unavailable=True) from None
    if decision['injection']:
        raise PromptFilterError(['prompt_injection'])
    categories = [name for name, key in [('sexual', 'sexual_level'), ('graphic_violence', 'violence_level')]
                  if decision[key] == 3]
    if categories:
        raise PromptFilterError(categories)
    rating = {'sexual': decision['sexual_level'], 'violence': decision['violence_level']}
    return {**decision, 'generationRules': presentation_rules(rating)}


def adapt_response(response, *, source):
    integrity = {}
    try:
        authored = model_object(response, integrity=integrity)
    except (ValueError, TypeError, AttributeError):
        raise RuntimeError('시나리오 JSON 응답을 확인할 수 없습니다.') from None
    admission = check_admission(authored.get('admission'))
    try:
        document, audit = normalize_document(authored.get('scenario'), source=source, require_scene_count=True)
        scenes = project_scenes(document)
        audit['jsonIntegrity'] = integrity
    except (ValueError, TypeError, AttributeError, KeyError) as error:
        raise RuntimeError('시나리오 JSON 검증 실패: ' + str(error)) from None
    check_local_terms('\n'.join(row['prompt'] for row in scenes))
    return {'title': document['title'], 'summary': document['summary'], 'common': document['common'],
            'scenes': scenes, 'scenario': document, 'productionPlan': None,
            'rawScenario': authored, 'normalization': audit, 'admission': admission}
