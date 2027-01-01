"""Build explicit, non-fabricated diagnostics for previs API responses."""
from copy import deepcopy
import hashlib
import json
import re


def record_recovery_decision(trace, decision):
    """Bound server-only diagnostics, never scene data or execution decisions."""
    if trace is None:return
    trace.setdefault('limit',128);trace.setdefault('decisions',[]);trace.setdefault('omitted',0)
    if len(trace['decisions'])<trace['limit']:trace['decisions'].append(deepcopy(decision))
    else:trace['omitted']+=1


def validation_issue_details(scene, issues, registry=None):
    """Resolve error paths against this stage's snapshot without altering it."""
    scene=scene if isinstance(scene,dict) else {}
    rows=scene.get('subjects',[])
    objects={r['id']:r for r in rows if isinstance(r,dict) and isinstance(r.get('id'),str)} if isinstance(rows,list) else {}
    known={r['id']:r for r in (registry or {}).get('objects',[])}
    def resolve(path):
        value=scene
        try:
            for key,index in re.findall(r'([A-Za-z_][A-Za-z_0-9]*)|\[([0-9]+)\]',path):
                value=value[key] if key else value[int(index)]
            return value
        except (KeyError,IndexError,TypeError):return None
    def describe(ident):
        obj=objects.get(ident,{}) if isinstance(ident,str) else {}
        fixed=known.get(ident,{}) if isinstance(ident,str) else {}
        return {'id':ident,'label':obj.get('label',fixed.get('label')),'kind':obj.get('kind'),
            'found':bool(obj),'fixedKind':fixed.get('kind'),'registered':ident in known if isinstance(ident,str) else False,
            'reservedCandidate':ident in (registry or {}).get('candidateIds',[]) if isinstance(ident,str) else False}
    result=[]
    for issue in issues:
        path=issue.get('path','');actual=resolve(path);expected=deepcopy(issue.get('expected'))
        action_path=re.match(r'(?:beats\[\d+\]\.actions\[\d+\]|tracks\[\d+\])',path)
        action=resolve(action_path[0]) if action_path else None
        detail={'path':path,'message':issue.get('message'),'actual':deepcopy(actual),
                'expected':expected,'category':'reference','relatedObjects':{}}
        if path=='subjects' and issue.get('objectId'):
            ident=issue['objectId'];detail.update(category='object_inventory',actual=describe(ident),expected=deepcopy(known.get(ident)))
        elif path.startswith('subjects['):
            row=resolve(path.split(']')[0]+']')
            detail['category']='object_identity'
            if isinstance(row,dict):detail['relatedObjects']['subject']=describe(row.get('id'))
        if isinstance(action,dict):
            detail['action']={k:deepcopy(action.get(k)) for k in
                ('subject','action','target','hand','ownership','releaseTarget','position','yaw','bodyPart','tracking','motion')}
            detail['relatedObjects']={k:describe(action.get(k)) for k in ('subject','target','releaseTarget')}
            if path.endswith('.subject') and action.get('action') in ('hold','reach'):
                detail.update(category='actor_role',expected={'kind':'human','reference':'registered_scene_object'})
            elif path.endswith('.target') and action.get('ownership') in ('release','transfer'):
                detail.update(category='ownership',expected={'kind':'prop','role':'manipulated_item'})
            elif path.endswith('.releaseTarget'):
                detail.update(category='ownership',expected={'kind':'prop','ownership':'release','differentFrom':action.get('target')})
        if detail['expected'] is None:
            detail['expected']={'rule':issue.get('message'),'objectId':issue.get('objectId')}
        result.append(detail)
    return result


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
    return {'objectRegistryValidation':deepcopy(job.get('objectRegistryValidation')),
            'pythonValidationWarnings':deepcopy(job.get('pythonValidationWarnings')),
            'previsValidationSkips':deepcopy(job.get('previsValidationSkips')),
            'previsFallback':deepcopy(job.get('previsFallback')),
            'executionPreflight':deepcopy(job.get('executionPreflight')),
            'executionPreparation':deepcopy(job.get('executionPreparation')),
            'scopedPreflight': {'issues': deepcopy((job.get('scopedPreflight') or {}).get('issues', [])),
                                'attemptCount': len((job.get('scopedPreflight') or {}).get('attempts', ())),
                                'rejectedTravel': [
                                    deepcopy(row['travelFeedback'])
                                    for row in (job.get('scopedPreflight') or {}).get('attempts', ())
                                    if row.get('travelFeedback')
                                ]},
            'aiRepairBudget': deepcopy(job.get('aiRepairBudget')),
            'designCoverage':deepcopy(job.get('designCoverage')),
            'sceneInformationPreservation':deepcopy(job.get('sceneInformationPreservation')),
            'postureSupportDesign':deepcopy(job.get('postureSupportDesign')),
            'postureSupportRepairs':deepcopy(job.get('postureSupportRepairs')),
            'sceneRenderGate':deepcopy(job.get('sceneRenderGate')),
            'executionStructure':deepcopy(job.get('executionStructure')),
            'executionFailure':deepcopy(job.get('executionFailure')),
            'projectCreation':deepcopy(job.get('projectCreation')),
            'spatialPreflight':deepcopy(job.get('spatialPreflight')),
            'spatialCoverage':deepcopy(job.get('spatialCoverage')),
            'sourceSpatialAnchors':deepcopy(job.get('sourceSpatialAnchors')),
            'spatialPipeline':deepcopy(job.get('spatialPipeline')),
            'spatialDesignInput':deepcopy(job.get('spatialDesignInput')),
            'motionCapabilities':deepcopy(job.get('motionCapabilities')),
            'hybridEligibility':deepcopy(job.get('hybridEligibility')),
            'spatialImplementation':deepcopy(job.get('spatialImplementation')),
            'spatialBackgroundImages':deepcopy(job.get('spatialBackgroundImages')),
            'canonicalNormalization': {'status': job.get('canonicalSceneStatus', 'not_started'),
                                       'changes': deepcopy(job.get('normalizationChanges')),
                                       'errors': deepcopy(job.get('designValidation'))},
            'executionAudit':deepcopy(job.get('intentQuality')),
            'pipelineTiming':deepcopy(job.get('pipelineTiming')),
            'cameraReferences': camera_references,
            'screenComposition': deepcopy(runtime.get('screenComposition')),
            'secondaryVisibility': deepcopy(runtime.get('secondaryVisibility')),
            'backgroundPlacement': deepcopy((job.get('serverSceneCorrection') or {}).get('backgroundPlacement')),
            'cameraProjection': deepcopy(runtime.get('projectionWarnings')),
            'cameraReframePlan': deepcopy(job.get('cameraReframePlan')),
            'mouthPreviewEnabled': bool(runtime.get('mouthPreviewEnabled')),
            'cameraDirection': deepcopy(runtime.get('cameraDirection')),
            'cameraRefit': deepcopy(runtime.get('cameraRefit')),
            'pointing': deepcopy(runtime.get('pointingDiagnostics')),
            'facing': deepcopy(runtime.get('facingDiagnostics')),
            'cameraMotionWarnings': deepcopy(runtime.get('cameraMotionWarnings')),
            'sceneState': deepcopy(job.get('sceneState')),
            'sceneAdapter': deepcopy(job.get('sceneAdapter')),
            'revisionApplication':deepcopy(job.get('revisionApplication')),
            'sceneAdapterCompletion': deepcopy(job.get('sceneAdapterCompletion')),
            'directBlenderAnalysis': deepcopy(job.get('directBlenderAnalysis')),
            'designModels':{'initialRequested':job.get('chatModel'),'initialActual':job.get('initialDesignModel'),
                            'repairConfigured':job.get('repairModel')},
            'runtimeRepairDesignBudget':deepcopy(job.get('runtimeRepairDesignBudget')),
            'runtimeCorrectionBudget':deepcopy(job.get('runtimeCorrectionBudget')),
            'runtimeCorrectionAttempts':deepcopy(job.get('runtimeCorrectionAttempts')),
            'scopedRepairResponses':deepcopy(job.get('scopedRepairResponses')),
            'previsRegeneration':deepcopy(job.get('previsRegeneration')),
            'pythonExtraction': deepcopy(job.get('pythonPromptHints')),
            'aiOriginalObjects': deepcopy(raw.get('subjects')) if isinstance(raw, dict) else None,
            'pythonAddedObjects': deepcopy(job.get('objectUnion')),
            'relations': deepcopy(relations),
            'relationProvenance':deepcopy(quality.get('provenance') or {'status':'unavailable'}),
            'relationConflictCheck': {'status': status, 'error': quality.get('error')},
            'objectTraces': traces,
            'occlusionCorrection': {'status': 'performed' if (runtime.get('secondaryVisibility') or {}).get('hidden') else 'not_performed',
                                    'mode':'secondary_render_visibility',
                                    'details':deepcopy(runtime.get('secondaryVisibility'))},
            'revalidation': {'status': 'passed' if corrections and quality.get('status') == 'passed' else 'not_performed',
                             'scope': '관계 보정 후 좌표 재검사' if corrections else None},
            'dependencyRecalculation': {'status': 'performed' if (corrections or (quality.get('relativeExecution') or {}).get('changes') or quality.get('distanceCorrections') or (quality.get('initialOwnership') or {}).get('changes')) else 'not_performed',
                                        'changes': deepcopy(quality.get('dependencyCorrections')),
                                        'relativeExecution':deepcopy(quality.get('relativeExecution')),
                                        'initialOwnership':deepcopy(quality.get('initialOwnership')),
                                        'distanceCorrections':deepcopy(quality.get('distanceCorrections')),
                                        'graph': deepcopy(quality.get('dependencies'))},
            'runtimeValidation': deepcopy(job.get('runtimeValidation'))}


def previs_validation_signatures(job):
    """Identify repeatable validation findings without persisting prompts or raw issue payloads."""
    stages = [
        (row.get('stage', 'scene_design'), row.get('issues', []))
        for row in (job.get('previsRegeneration') or {}).get('rejectedAttempts', [])
    ]
    stages.extend((row['stage'], row.get('issues', []))
                  for row in job.get('pythonValidationWarnings', []) if row.get('stage') == 'scene_design')
    stages.extend(
        (stage, (job.get(key) or {}).get('issues', []))
        for stage, key in (('execution_preflight', 'executionPreflight'), ('runtime_validation', 'sceneRenderGate'))
    )
    signatures = {}
    for stage, issues in stages:
        for row in issues:
            kind = row.get('kind')
            if not kind or row.get('status') == 'unverified':
                continue
            if kind == 'ai_execution_preflight' and not row.get('message'):
                continue
            subject = row.get('objectId') or row.get('subject')
            actions = sorted(action for action in (row.get('actions') or []) if isinstance(action, str))
            path = None if kind == 'action_channel_overlap' else row.get('path')
            tokens = [stage, kind, path, subject, row.get('target'), row.get('channel'), actions,
                      row.get('reason'), row.get('missingCards'),
                      row.get('message') if kind == 'ai_execution_preflight' else None]
            digest = hashlib.sha256(json.dumps(tokens, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            signatures[digest] = {'stage': stage, 'kind': kind, 'subject': subject, 'actions': actions}
    return signatures
