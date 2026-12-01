"""Build explicit, non-fabricated diagnostics for previs API responses."""
from copy import deepcopy


def _positions(value):
    subjects = value.get('subjects', []) if isinstance(value, dict) else []
    return {s['id']: s.get('position') for s in subjects if isinstance(s, dict) and isinstance(s.get('id'), str)}


def _different(a, b):
    if not (isinstance(a, list) and isinstance(b, list) and len(a) == len(b) == 3):
        return None
    if any(type(v) not in (int, float) for v in a + b):
        return None
    return any(abs(x-y) > 1e-4 for x, y in zip(a, b))


def build_previs_diagnostics(job):
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_adapter_recovery import stabilization_metrics
    metrics=stabilization_metrics(job)
    raw = job.get('rawSceneDirection') or {}
    before = _positions(job.get('sceneDesignBeforeCorrection'))
    original = _positions(raw)
    relations = (job.get('sceneDirection') or {}).get('relations') or []
    quality = job.get('relationQuality') or {}
    after = _positions(job.get('sceneDesign')) if quality.get('status') == 'passed' else {}
    runtime = (job.get('serverSceneCorrection') or {}).get('runtime') or {}
    measured = runtime.get('objectPositions') or {}
    visibility = (job.get('runtimeValidation') or {}).get('visibility') or {}
    visible = {row.get('subject'): row for row in visibility.get('subjects', []) if isinstance(row, dict)}
    traces = []
    for ident in dict.fromkeys([*original, *before, *after, *measured]):
        matches = [r for r in relations if isinstance(r, dict) and r.get('subject') == ident] or [None]
        for relation in matches:
            pos = measured.get(ident) or {}
            actual = pos.get('final')
            initial_motion = pos.get('afterMotionApplied')
            block = visible.get(pos.get('rootName')) or {}
            traces.append({'objectId': ident, 'relation': relation.get('kind') if relation else None,
                'target': relation.get('target') if relation else None,
                'trace': {'aiOriginalPosition': original.get(ident), 'beforeCorrection': before.get(ident),
                          'afterCorrection': after.get(ident), 'blenderCreatedPosition': pos.get('created'),
                          'afterMotionApplied': initial_motion, 'finalPosition': actual,
                          'motionEndPosition': pos.get('motionEnd'), 'sampleFrame': pos.get('sampleFrame'),
                          'measurementStage': 'blender_scene_build_before_render' if pos else None},
                'validation': {'relationSatisfied': None, 'blockedFramesBefore': None,
                               'blockedFramesAfter': block.get('blockedBodyFrames'),
                               'positionOverwritten': _different(initial_motion, actual),
                               'createdDiffersFromPlanned': _different(after.get(ident), pos.get('created'))},
                'aiRetryCount': None})
    corrections = quality.get('corrections') or []
    status = quality.get('status') if relations and quality.get('status') else 'not_checked'
    design = job.get('sceneDesign')
    camera_references = None
    if isinstance(design, dict):
        camera_references = [
            {'subject': track.get('subject'), 'action': track.get('action'),
             'start': track.get('start'), 'end': track.get('end'),
             'handling': 'direction_target' if track.get('action') in ('point', 'reach') else 'reference_only'}
            for track in design.get('tracks', [])
            if isinstance(track, dict) and track.get('target') == 'camera'
        ]
    return {'modelDataIntegrity': deepcopy(job.get('modelDataIntegrity')),
            'responseRecovery':deepcopy(job.get('responseRecovery')),
            'pipelineStates':{
                'initialGeneration':(job.get('rawSceneModelResponse') or {}).get('status'),
                'responseRecovery':(job.get('responseRecovery') or {}).get('status'),
                'semanticConversion':(job.get('semanticConversion') or {}).get('status'),
                'remoteExecution':(job.get('remoteExecution') or {}).get('status'),
                'mp4Available':any(m.get('mediaType')=='video/mp4' for m in job.get('media') or []),
                'intentCoverage':(job.get('requiredExecutionValidation') or {}).get('intentCoverage','unverified')},
            'semanticIntegrityRecovery': deepcopy(job.get('semanticIntegrityRecovery')),
            'canonicalNormalization': {'status': job.get('canonicalSceneStatus', 'not_started'),
                                       'changes': deepcopy(job.get('normalizationChanges')),
                                       'errors': deepcopy(job.get('designValidation'))},
            'requirementLedger': deepcopy(job.get('requirementLedger')),
            'requiredExecutionValidation':deepcopy(job.get('requiredExecutionValidation')),
            'relationshipValidation':deepcopy(job.get('relationshipValidation')),
            'executionRecovery':deepcopy(job.get('executionRecovery')),
            'adapterRecovery':deepcopy(job.get('adapterRecovery')),
            'stabilizationMetrics':metrics,
            'executionValueSources':deepcopy((job.get('executionFieldCompletion') or {}).get('valueSources')),
            'spatialValidation':deepcopy(runtime.get('spatialValidation') or job.get('spatialValidation')),
            'environmentExecution':deepcopy(runtime.get('environmentExecution')),
            'spatialRepairBudget':deepcopy(job.get('spatialRepairBudget')),
            'spatialRepairAttempts':[{'issues':deepcopy(a.get('issues'))} for a in job.get('spatialRepairAttempts',[])],
            'remoteExecution': {key: deepcopy((job.get('remoteExecution') or {}).get(key))
                                for key in ('mode','fingerprint','status','currentStep','revision','sequence','steps')},
            'cameraReferences': camera_references,
            'screenComposition': deepcopy(runtime.get('screenComposition')),
            'secondaryVisibility': deepcopy(runtime.get('secondaryVisibility')),
            'backgroundPlacement': deepcopy((job.get('serverSceneCorrection') or {}).get('backgroundPlacement')),
            'cameraProjection': deepcopy(runtime.get('projectionWarnings')),
            'pointing': deepcopy(runtime.get('pointingDiagnostics')),
            'facing': deepcopy(runtime.get('facingDiagnostics')),
            'interactions': deepcopy(runtime.get('interactionDiagnostics')),
            'cameraMotionWarnings': deepcopy(runtime.get('cameraMotionWarnings')),
            'sceneState': deepcopy(job.get('sceneState')),
            'sceneAdapter': deepcopy(job.get('sceneAdapter')),
            'revisionApplication':deepcopy(job.get('revisionApplication')),
            'sceneAdapterCompletion': deepcopy(job.get('sceneAdapterCompletion')),
            'semanticConversion': deepcopy(job.get('semanticConversion')),
            'pythonExtraction': deepcopy(job.get('pythonPromptHints')),
            'aiOriginalObjects': deepcopy(raw.get('subjects')) if isinstance(raw, dict) else None,
            'pythonAddedObjects': deepcopy(job.get('objectUnion')),
            'relations': deepcopy(relations),
            'relationProvenance': {'status': 'not_implemented', 'priority': None},
            'relationConflictCheck': {'status': status, 'error': quality.get('error')},
            'objectTraces': traces,
            'occlusionCorrection': {'status': 'performed' if (runtime.get('secondaryVisibility') or {}).get('hidden') else 'not_performed',
                                    'mode':'secondary_render_visibility',
                                    'details':deepcopy(runtime.get('secondaryVisibility'))},
            'revalidation': {'status': 'passed' if corrections and quality.get('status') == 'passed' else 'not_performed',
                             'scope': '관계 보정 후 좌표 재검사' if corrections else None},
            'dependencyRecalculation': {'status': 'performed' if corrections and 'dependencyCorrections' in quality else 'not_performed',
                                        'changes': deepcopy(quality.get('dependencyCorrections')),
                                        'graph': deepcopy(quality.get('dependencies'))},
            'runtimeValidation': deepcopy(job.get('runtimeValidation'))}
