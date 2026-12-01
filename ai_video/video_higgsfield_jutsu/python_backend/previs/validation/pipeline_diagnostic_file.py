"""Terminal, local-only evidence export. Recorded evidence is not a quality verdict."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
from uuid import UUID, uuid4

from ai_video.ai_trace import merge_exchanges, sanitize_trace


AREAS = (
    ('aiMeaning', 'AI 의미 설계',
     ('rawSceneModelResponse', 'rawSceneDirection', 'normalizedSceneDirection',
      'modelDataIntegrity', 'semanticIntegrityRecovery', 'scenarioProduction',
      'canonicalSceneStatus', 'normalizationChanges', 'designValidation'),
     ('previs_semantic_design', 'scene_adapter_completion')),
    ('pythonExecution', 'Python 의미→실행 변환',
     ('semanticConversion', 'sceneAdapter', 'sceneAdapterCompletion', 'sceneDirection',
      'sceneDesignBeforeCorrection', 'sceneDesign', 'serverSceneCorrection',
      'sceneState', 'requirementLedger', 'requiredExecutionValidation',
      'relationshipValidation', 'relationshipPreflight', 'relationshipRepair',
      'runtimeValidation', 'designExecutionValidation', 'relationQuality',
      'intentQuality', 'cameraQuality', 'spatialValidation', 'executionRecovery',
      'adapterRecovery', 'executionFieldCompletion', 'spatialRepairAttempts'), ()),
    ('assetMapping', '에셋 분석 및 매핑',
     ('assetDiagnostics', 'assetAnalysis', 'assetMapping', 'assetParts',
      'mappingAttempts', 'spatialGuides', 'spatial', 'guideBundle'),
     ('spatial_asset_mapping', 'spatial_guide_verification', 'character_sheet_analysis')),
    ('finalVideoInput', '최종 영상 입력 조합',
     ('outputAdapter', 'outputAdapterHistory', 'promptConsolidation', 'promptBudget',
      'modelDelivery', 'executionDelivery', 'inputValidation', 'videoPreparation'),
     ('video_input_review', 'character_direction')),
)


def build_pipeline_diagnostic(job, events, *, state, error=None):
    metadata = job.get('metadata') or {}
    exchanges = merge_exchanges(job.get('aiExchanges'), metadata.get('aiExchanges'),
        [e['value'] for e in events if e.get('type') == 'ai_exchange' and isinstance(e.get('value'), dict)])
    areas = {}
    for priority, (key, name, fields, stages) in enumerate(AREAS, 1):
        evidence = {field: deepcopy(job[field] if field in job else metadata[field])
                    for field in fields if field in job or field in metadata}
        calls = [row for row in exchanges if row.get('stage') in stages]
        areas[key] = {'priority': priority, 'name': name,
            'status': 'recorded' if evidence or calls else 'not_started',
            'validationStatus': 'not_inferred',
            'evidence': evidence, 'aiExchangeIds': [r.get('id') for r in calls],
            'unavailableFields': [field for field in fields if field not in evidence],
            'generationDiagnostics': [
                {'exchangeId': r.get('id'), 'stage': r.get('stage'), 'status': r.get('status'),
                 'httpStatus': r.get('httpStatus'), 'responseIntegrity': r.get('responseIntegrity'),
                 'diagnostics': (r.get('response') or {}).get('generation_diagnostics'),
                 'usage': (r.get('response') or {}).get('usage'), 'error': r.get('error')}
                for r in calls if isinstance(r.get('response'), dict) or r.get('error')]}
    report = {'version': 1, 'jobId': job['id'],
        'createdAt': datetime.now(timezone.utc).isoformat(),
        'capturePoint': 'before_previs_terminal_result',
        'outcome': {'state': state, 'error': error},
        'request': {k: deepcopy(job[k]) for k in ('request', 'scenePrompt', 'duration', 'aspect') if k in job},
        'areas': areas, 'aiExchanges': exchanges,
        'events': deepcopy(events),
        'notes': ['recorded means evidence available, not validation passed.',
                  'not_started means no stage evidence at capture time; legacy missing evidence cannot prove execution absence.',
                  'Final video preparation usually runs after previs; downstream evidence is not fabricated.',
                  'outputAdapter objects/camera/etc are subsets of direction, not additive totals.',
                  'Credentials, binary data and signed URLs are masked; no additional AI calls.']}
    return sanitize_trace(report)


def write_pipeline_diagnostic(root, job, events, *, state, error=None):
    identifier = str(UUID(job['id']))
    relative = Path('runtime/archive') / f'previs-diagnostics-{identifier}.json'
    target = Path(root) / relative
    report = build_pipeline_diagnostic(job, events, state=state, error=error)
    target.parent.mkdir(parents=True, exist_ok=True)
    # A short sibling filename also works under Windows' legacy path limit.
    temporary = target.with_name(uuid4().hex + '.part')
    try:
        temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return {'status': 'saved', 'relativePath': relative.as_posix(), 'fileName': target.name,
            'capturePoint': report['capturePoint']}
