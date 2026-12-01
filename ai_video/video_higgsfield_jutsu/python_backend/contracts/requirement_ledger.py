"""Model-independent requirement scope and conservative Blender evidence audit.

Authored data selects what to inspect; it is never proof that it was executed.
This module has no model calls, scene mutation, render calls or retry loop.
"""
from copy import deepcopy
import json
import math
import re

VERSION = 'scoped-requirements-v1'
DELIVERY_HEADER = 'FINAL DELIVERY REQUIREMENTS — RETAINED USER INTENT\n'
FINAL_KINDS = frozenset(('appearance', 'dialogue', 'emotion', 'audio'))


def _rows(value):
    return value if isinstance(value, list) else []


def _vector(value, size):
    return isinstance(value, list) and len(value) == size and all(
        type(v) in (int, float) and math.isfinite(v) for v in value)


def normalize_requirement(row):
    row = deepcopy(row)
    if row.get('kind') == 'object' and row.get('value') in ('visible', 'hidden'):
        row['normalization'] = {'original': {k: row.get(k) for k in ('kind', 'value', 'stage')},
                                'reason': 'object_visibility_value_uses_visibility_checker'}
        row['kind'] = 'visibility'
    return row


def requirement_scope(row):
    """Visibility is classified by purpose, never by 'hidden' alone."""
    row = normalize_requirement(row)
    default = 'final' if row.get('kind') in FINAL_KINDS else 'common'
    if row.get('kind') == 'visibility' and 'stage' not in row and 'purpose' not in row:
        return 'unresolved', 'unresolved'
    stage = row.get('stage', default)
    if stage not in ('common', 'previs', 'final'):
        stage = 'unresolved'
    purpose = row.get('purpose', 'presentation' if default == 'final' else 'structure')
    if row.get('kind') == 'visibility' and purpose == 'presentation':
        stage = 'final'
    return stage, purpose


def previs_requirement_source(direction, source):
    """Exclude confirmed final-only quotes from Python execution heuristics."""
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_intent import source_quote_match
    result = str(source or '')
    rows = [r for r in _rows((direction or {}).get('requirements')) if isinstance(r, dict)]
    structural = {r.get('sourceQuote') for r in rows if requirement_scope(r)[0] in ('previs', 'common')}
    for row in rows:
        quote = row.get('sourceQuote')
        if requirement_scope(row)[0] != 'final' or quote in structural or not source_quote_match(quote, result):
            continue
        # Never remove unverified/paraphrased text or a larger surrounding sentence.
        for variant in (quote, quote.replace('\\n', '\n').replace('\r\n', '\n')):
            result = result.replace(variant, '')
    return result


def _samples(row, design, runtime):
    indices = row.get('beats', [])
    windows = [(s['start'], s['end']) for s in _rows(design.get('scenes'))
               if s.get('sourceBeat') in indices]
    if indices and not windows:
        return []
    return [r for r in _rows((runtime.get('screenComposition') or {}).get('samples'))
            if isinstance(r, dict) and type(r.get('time')) in (int, float)
            and math.isfinite(r['time']) and (not windows or any(a <= r['time'] < b for a, b in windows))
            and (not indices or 'shot' not in r or type(r.get('shot')) is int
                 and 0<=r['shot']<len(design.get('scenes',[]))
                 and design['scenes'][r['shot']].get('sourceBeat') in indices)]


def _action_evidence(row, runtime, samples):
    evidence = []
    subjects = row.get('subjects', [])
    if not subjects:
        return 'unverified', evidence
    for subject in subjects:
        matches = [r for r in _rows(((runtime.get('interactionDiagnostics') or {}).get('actionCoverage') or {}).get('requirements'))
                   if isinstance(r, dict) and r.get('kind') == row.get('value')
                   and subject in _rows(r.get('actors')) and r.get('status') == 'matched'
                   and (r.get('evidence') or {}).get('confirmed') is True
                   and (r.get('evidence') or {}).get('observedFrames', 0) > 0]
        if row.get('beats'):
            matches = [r for r in matches if any(r.get('start', math.inf) <= s['time'] < r.get('end', -math.inf) for s in samples)]
        if not matches:
            return 'unverified', evidence
        evidence.append({'source': 'blender_measured_action', 'objectId': subject, 'measurements': deepcopy(matches)})
    return 'fulfilled', evidence


def _measured_check(row, design, runtime):
    kind, value, subjects = row.get('kind'), row.get('value'), row.get('subjects', [])
    samples = _samples(row, design, runtime)
    positions = runtime.get('objectPositions') or {}
    evidence = []
    if kind in ('spatial','interaction','continuity') and value in ('inside','parented_to','attached_to','moves_with','supported_by','touching'):
        checks=(runtime.get('spatialValidation') or {}).get('relationships',[])
        for subject in subjects:
            matches=[r for r in checks if r.get('subject')==subject and r.get('kind')==value
                and (not row.get('target') or r.get('target')==row['target'])]
            if not matches:return 'unverified',evidence
            for measured in matches:
                if (measured.get('source')!='evaluated_world_geometry' or measured.get('testedFrames',0)<=0
                        or measured.get('testedFrames')!=measured.get('expectedFrames')):return 'unverified',evidence
                evidence.append({'source':'blender_measured_relationship','measurement':deepcopy(measured),'passed':measured.get('passed') is True})
        return ('fulfilled' if all(e['passed'] for e in evidence) else 'unmet') if evidence else 'unverified',evidence
    if kind == 'time':
        if value in ('sequential', 'simultaneous') and len(subjects) >= 2:
            observed = []
            confirmed_ranges = []
            coverage = ((runtime.get('interactionDiagnostics') or {}).get('actionCoverage') or {})
            for subject in subjects:
                measured = [r.get('evidence') or {} for r in _rows(coverage.get('requirements'))
                            if subject in _rows(r.get('actors')) and r.get('status') == 'matched'
                            and (r.get('evidence') or {}).get('confirmed') is True]
                intervals = [(e.get('firstConfirmedFrame'), e.get('lastConfirmedFrame')) for e in measured]
                intervals = [(a, b) for a, b in intervals if type(a) is int and type(b) is int and b >= a]
                if not intervals:
                    return 'unverified', evidence
                if row.get('beats'):
                    # Require the measured event to lie inside the selected execution samples.
                    frames = [s['frame'] for s in samples if type(s.get('frame')) is int]
                    intervals = [(a,b) for a,b in intervals if frames and min(frames) <= a <= b <= max(frames)]
                if len(intervals) != 1:
                    return 'unverified', evidence
                observed.append(intervals[0])
                confirmed_ranges.append(next((e.get('confirmedFrameRanges', []) for e in measured
                    if (e.get('firstConfirmedFrame'),e.get('lastConfirmedFrame')) == intervals[0]), []))
                evidence.append({'source': 'blender_measured_action_frames', 'objectId': subject,
                                 'firstConfirmedFrame': intervals[0][0], 'lastConfirmedFrame': intervals[0][1]})
            passed = (all(a[1] < b[0] for a,b in zip(observed, observed[1:])) if value == 'sequential'
                      else max(a for a,b in observed) <= min(b for a,b in observed))
            if value == 'simultaneous' and passed:
                if not all(confirmed_ranges):
                    return 'unverified', evidence
                overlap = confirmed_ranges[0]
                for intervals in confirmed_ranges[1:]:
                    overlap = [[max(a,c),min(b,d)] for a,b in overlap for c,d in intervals if max(a,c) <= min(b,d)]
                passed = bool(overlap)
                evidence.append({'source': 'blender_confirmed_frame_intersection', 'ranges': deepcopy(overlap)})
            return ('fulfilled' if passed else 'unmet'), evidence
        try:
            requested = float(value)
        except (TypeError, ValueError):
            return 'unverified', evidence
        if row.get('beats'):
            return 'unverified', evidence
        frames = (runtime.get('cameraQuality') or {}).get('frames')
        if not math.isfinite(requested) or requested <= 0 or type(frames) is not int or frames <= 0:
            return 'unverified', evidence
        # Declarative scene runtime explicitly runs at 24 fps.
        evidence.append({'source': 'blender_executed_frame_count', 'frames': frames,
                         'fps': 24, 'durationSeconds': frames/24, 'requestedSeconds': requested})
        return ('fulfilled' if abs(frames/24-requested) < 1/24 else 'unmet'), evidence
    if kind == 'object' and value == 'present' and subjects:
        for subject in subjects:
            actual = positions.get(subject) or {}
            if not actual.get('rootName') or not _vector(actual.get('created'), 3):
                return ('unmet' if positions else 'unverified'), evidence
            evidence.append({'source': 'blender_world_geometry', 'objectId': subject,
                             'created': actual['created'], 'final': actual.get('final'),
                             'frame': actual.get('sampleFrame')})
        return 'fulfilled', evidence
    if kind in ('action', 'interaction'):
        if kind=='action' and value=='move' and subjects:
            for subject in subjects:
                positions=[next((o.get('worldPosition') for o in _rows(s.get('subjects')) if o.get('id')==subject),None) for s in samples]
                if len(positions)<2 or not all(_vector(p,3) for p in positions):return 'unverified',evidence
                displacement=max(math.dist(positions[0],p) for p in positions)
                evidence.append({'source':'blender_measured_root_movement','objectId':subject,
                    'sampleCount':len(positions),'maxDisplacement':displacement,'passed':displacement>.02})
            return ('fulfilled' if all(e['passed'] for e in evidence) else 'unmet'),evidence
        return _action_evidence(row, runtime, samples)
    if kind == 'spatial' and len(subjects) == 1 and isinstance(row.get('target'), str):
        reference = row.get('referenceFrame', 'screen')
        for sample in samples:
            objects = {o.get('id'): o for o in _rows(sample.get('subjects')) if isinstance(o, dict)}
            a, b = objects.get(subjects[0], {}), objects.get(row['target'], {})
            if reference == 'screen' and value in ('left_of', 'right_of'):
                if not all(_vector(o.get('center'), 2) and o.get('inFront') is True for o in (a, b)):
                    return 'unverified', evidence
                delta = a['center'][0] - b['center'][0]
            elif reference == 'world' and value in ('left_of', 'right_of'):
                if not all(_vector(o.get('worldPosition'), 3) for o in (a, b)):
                    return 'unverified', evidence
                delta = a['worldPosition'][0] - b['worldPosition'][0]
            elif reference == 'screen' and value in ('behind', 'in_front_of'):
                depths = [o.get('cameraDepth') for o in (a, b)]
                if not all(type(d) in (int, float) and math.isfinite(d) for d in depths):
                    return 'unverified', evidence
                delta = depths[0] - depths[1]
            else:
                return 'unverified', evidence
            passed = delta < -.001 if value in ('left_of', 'in_front_of') else delta > .001
            evidence.append({'source': 'blender_evaluated_projection' if reference == 'screen' else 'blender_world_geometry',
                             'frame': sample.get('frame'), 'time': sample['time'], 'delta': delta, 'passed': passed})
        return ('fulfilled' if all(e['passed'] for e in evidence) else 'unmet') if evidence else 'unverified', evidence
    if kind == 'continuity' and value == 'stationary' and subjects:
        for subject in subjects:
            measured = [next((o.get('worldPosition') for o in _rows(s.get('subjects')) if o.get('id') == subject), None) for s in samples]
            if len(measured) < 2 or not all(_vector(p, 3) for p in measured):
                return 'unverified', evidence
            displacement = max(math.dist(measured[0], p) for p in measured)
            evidence.append({'source': 'blender_world_geometry', 'objectId': subject,
                             'sampleCount': len(measured), 'maxDisplacement': displacement,
                             'toleranceMetres': .02, 'passed': displacement <= .02})
        return ('fulfilled' if all(e['passed'] for e in evidence) else 'unmet'), evidence
    if kind == 'camera' and value in ('push','pull','track','orbit','pan'):
        from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.scene_motion import camera_motion_verdict
        groups={}
        for sample in samples:groups.setdefault(sample.get('shot',0),[]).append(sample)
        statuses=[]
        for index,group in groups.items():
            state,measured=camera_motion_verdict(group,value,subjects)
            statuses.append(state);evidence.append({'source':'blender_evaluated_camera_motion','shot':index,'measurement':measured,'passed':state=='fulfilled'})
        return ('unverified' if not statuses or 'unverified' in statuses else 'unmet' if 'unmet' in statuses else 'fulfilled'),evidence
    if kind == 'camera' and value == 'locked':
        cameras = [s.get('camera') or {} for s in samples]
        if len(cameras) < 2 or not all(_vector(c.get('position'), 3) and _vector(c.get('rotation'), 3) for c in cameras):
            return 'unverified', evidence
        # Compare within a shot; a cut is not camera drift.
        anchors = {}
        for sample, camera in zip(samples, cameras):
            anchor = anchors.setdefault(sample.get('shot'), camera)
            changed = (math.dist(anchor['position'], camera['position']) > .02 or
                       any(abs((a-b+math.pi) % (2*math.pi)-math.pi) > .002 for a,b in zip(anchor['rotation'],camera['rotation'])) or
                       abs(anchor.get('lens', 50)-camera.get('lens', 50)) > .002)
            evidence.append({'source': 'blender_evaluated_camera', 'frame': sample.get('frame'),
                             'camera': deepcopy(camera), 'passed': not changed})
        return ('fulfilled' if all(e['passed'] for e in evidence) else 'unmet'), evidence
    if kind == 'camera' and value in ('close', 'medium', 'full', 'wide'):
        for sample in samples:
            measured = (sample.get('framingByRequirement') or {}).get(row.get('id')) or sample.get('framingProjection') or {}
            if measured.get('source') == 'evaluated_blender_geometry' and measured.get('missingFocus'):
                return 'unmet', [{'source': 'blender_render_visibility', 'frame': sample.get('frame'),
                                   'missingFocus': deepcopy(measured['missingFocus'])}]
            if measured.get('source') != 'evaluated_blender_geometry' or measured.get('framing') != value or not measured.get('bounds'):
                return 'unverified', evidence
            if subjects and set(measured.get('focus', [])) != set(subjects):
                return 'unverified', evidence
            from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.scene_motion import camera_framing_policy, camera_framing_result
            shots=design.get('scenes') or []
            index=sample.get('shot')
            if not isinstance(index,int) or not 0<=index<len(shots):
                index=next((i for i,s in enumerate(shots) if s['start']<=sample['time']<s['end']),None)
            if index is not None:
                measured=camera_framing_result(measured,camera_framing_policy(design,index,sample['time'],value))
            evidence.append({'source': 'blender_evaluated_framing', 'frame': sample.get('frame'),
                             'measurement': deepcopy(measured), 'passed': not measured.get('issues')})
        return ('fulfilled' if all(e['passed'] for e in evidence) else 'unmet') if evidence else 'unverified', evidence
    if kind == 'visibility' and subjects and not row.get('beats'):
        for subject in subjects:
            root = (positions.get(subject) or {}).get('rootName')
            visibility = runtime.get('measuredVisibility') or {}
            actual = next((r for r in _rows(visibility.get('subjects')) if r.get('subject') == root), {})
            if value == 'visible' and visibility.get('checked') and actual.get('testedFrames', 0) > 0:
                evidence.append({'source': 'blender_visibility_raycast', 'objectId': subject,
                                 'measurement': deepcopy(actual), 'passed': actual.get('blockedBodyFrames') == 0})
            elif value == 'hidden' and samples and all(any(o.get('id') == subject and o.get('rendered') is False for o in _rows(s.get('subjects'))) for s in samples):
                evidence.append({'source': 'blender_render_visibility', 'objectId': subject,
                                 'sampleCount': len(samples), 'passed': True})
            else:
                return 'unverified', evidence
        return ('fulfilled' if all(e['passed'] for e in evidence) else 'unmet'), evidence
    # Geometry cannot prove emotion, dialogue, unsupported choreography or semantics.
    return 'unverified', evidence


def build_requirement_ledger(direction, design, runtime, source):
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_intent import source_quote_match
    rows = []
    for index, raw in enumerate(_rows((direction or {}).get('requirements'))):
        if not isinstance(raw, dict):
            continue
        row = normalize_requirement(raw)
        stage, purpose = requirement_scope(row)
        row.update(stage=stage, purpose=purpose, priority=row.get('priority', 'required'),
                   id=row.get('id') or 'requirement_' + str(index + 1),
                   sourceVerified=bool(source_quote_match(row.get('sourceQuote'), source)),
                   handlingStatus='unsupported', validationStatus='unverified', evidence=[])
        from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.relationship_adapter import relation_meaning,RELATION_CUES
        semantic=relation_meaning(row.get('value'),row.get('sourceQuote'),source) if row.get('kind') in ('spatial','interaction','action') and row.get('value') in RELATION_CUES else None
        if row.get('kind')=='continuity' and row.get('value')=='stationary':
            quote=str(row.get('sourceQuote') or '')
            explicit=bool(re.search(r'제자리|위치.{0,10}유지|이동하지|움직이지|\b(?:stationary|stay still|stays still|in place|no relocation)\b',quote,re.I))
            semantic={'semanticMatch':explicit if row['sourceVerified'] else None,'sourceVerified':row['sourceVerified'],'interpretation':'stationary_not_merely_persistent_posture'}
        row['semanticVerified']=semantic['semanticMatch'] if semantic else None
        if semantic and semantic['semanticMatch'] is not True:
            row['authoredPriority']=row['priority']
            row['priority']='recommended'
            row['semanticAssessment']=semantic
            row['handlingStatus']='implementation_assumption_unverified'
        if stage == 'final':
            row.update(handlingStatus='forwarded', validationStatus='not_applicable')
        elif row['sourceVerified'] and stage in ('previs', 'common') and not (semantic and semantic['semanticMatch'] is not True):
            status, evidence = _measured_check(row, design or {}, runtime or {})
            row.update(validationStatus=status, evidence=evidence,
                       handlingStatus='implemented' if evidence and status != 'unverified' else 'unconfirmed')
        if not row['sourceVerified']:
            row['handlingStatus'] = 'source_unverified'
        row['evidenceScope'] = 'measured_samples_only; no full semantic certification'
        rows.append(row)
    source_record=extract_source_requirements(source)
    return {'version': VERSION, 'sourceText': str(source or ''), 'requirements': rows,
            'sourceRequirements':source_record, 'sourceInventory':audit_source_inventory(source_record,design,runtime),
            'classificationStatus': 'available' if rows else 'unclassified',
            'coverageStatus': 'not_certified',
            'summary': {status: sum(r['validationStatus'] == status for r in rows)
                        for status in ('fulfilled', 'unmet', 'unverified', 'not_applicable')},
            'policy': {'fullDesignRetries': 0, 'fullPrevisRebuilds': 0,
                       'unmetHandling': 'record_warning_and_continue',
                       'finalPresentationVisibilityMayDiffer': True}}


def requirement_delivery_prompt(ledger):
    rows = [{k: deepcopy(r.get(k)) for k in ('id', 'kind', 'value', 'subjects', 'target', 'beats',
             'sourceQuote', 'stage', 'purpose', 'priority', 'validationStatus')} for r in _rows((ledger or {}).get('requirements'))
            if (r.get('stage') in ('common', 'final', 'unresolved') or
                r.get('stage') == 'previs' and r.get('validationStatus') == 'unverified')
            and r.get('sourceVerified') is True]
    indexed={r.get('id'):r for r in _rows((ledger or {}).get('requirements'))}
    for row in rows:
        if indexed.get(row.get('id'),{}).get('semanticVerified') is False:
            row.update(kind='source_intent',value=None,target=None,priority='recommended',
                       interpretation='source_quote_only; model-imposed physical relation rejected')
    if not rows:
        return ''
    return (DELIVERY_HEADER +
            'Apply these common/final requirements to guides and final video. Previs is a production structure view: '
            'final-only presentation concealment/reveal may intentionally differ from its object visibility. '
            'For those explicitly scoped presentation requirements, reference visibility/framing is not a demand to expose '
            'the object early. Preserve identity, world relationships and action order; apply only the specified final '
            'presentation difference. Previs not_applicable/unverified is not a failed final requirement or permission '
            'to discard it. Unresolved scope is retained user intent, not a structural execution command. '
            'Do not render this metadata as on-screen text.\n'
            + json.dumps(rows, ensure_ascii=False, separators=(',', ':')))


def requirement_delivery_section(text):
    """Keep the compact two-line delivery block when selecting opening context."""
    if DELIVERY_HEADER not in text:
        return ''
    content = text.split(DELIVERY_HEADER, 1)[1].splitlines()
    return DELIVERY_HEADER + '\n'.join(content[:2])

def audit_dialogue_timing(text, duration):
    """Source-quoted speech only; an estimate must never rewrite dialogue or timing."""
    source = str(text or '')
    pattern = re.compile(r'(?m)^[ \t>*-]*(?P<speaker>[^\n:：]{1,60})[:：][* \t]*(?:(?:\([^()\n]{0,160}\)|（[^（）\n]{0,160}）)\s*)*["“](?P<text>[^"”\n]+)["”]')
    lines = []
    previous_end = 0
    concurrent_context = False
    for match in pattern.finditer(source):
        speaker = match['speaker'].strip(' *_`')
        # Structural headings, style fields and arbitrary JSON are not dialogue.
        if any(word in speaker.lower() for word in ('camera','scene','style','카메라','배경','스타일','프롬프트')):
            continue
        words = match['text']
        korean = len(re.findall(r'[가-힣]',words))
        latin = len(re.findall(r"[A-Za-z]+(?:'[A-Za-z]+)?",words))
        estimated = round(korean/5 + latin/2.5,3)
        context = source[previous_end:match.start()]
        modes = list(re.finditer(r'동시에|함께|일제히|차례로|순서대로|\b(?:simultaneously|together|sequentially)\b',context,re.I))
        if modes:
            concurrent_context = not bool(re.search(r'차례로|순서대로|sequentially',modes[-1].group(),re.I))
        previous_end = match.end()
        simultaneous = concurrent_context or bool(re.search(r'함께|동시에|다같이|일동|\b(?:together|unison|all)\b|[+&]',speaker,re.I))
        lines.append({'speaker':speaker,'text':words,'sourceSpan':[match.start(),match.end()],
                      'mode':'simultaneous' if simultaneous else 'sequential',
                      'estimatedSeconds':estimated,'speakerResolution':'source_label_only'})
    singing = bool(re.search(r'노래|가창|합창|\b(?:sing|sings|singing|song|rap)\b',source,re.I))
    seconds, concurrent = 0.0, []
    for row in lines:
        if row['mode']=='simultaneous':
            concurrent.append(row['estimatedSeconds'])
        else:
            seconds += max(concurrent,default=0) + row['estimatedSeconds']
            concurrent=[]
    estimate = round(seconds + max(concurrent,default=0),3)
    status = ('not_applicable' if not lines else 'requires_tempo' if singing else
              'estimated_overflow' if estimate > float(duration) else 'within_estimate')
    return {'version':1,'lines':lines,'duration':duration,'estimatedSeconds':estimate,'status':status,
            'rateAssumption':{'koreanSyllablesPerSecond':5,'englishWordsPerSecond':2.5},
            'policy':'preserve_verbatim_warn_only','aiCalls':0}



def extract_source_requirements(source, assets=()):
    """Independent, literal source record; model-authored requirements are not its input."""
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.object_union import (
        extract_prompt_hints, requested_prop_counts,
    )
    text=str(source or '');hints=extract_prompt_hints(text)
    sentences=[part.strip() for part in re.split(r'[\n.!?]+',text) if part.strip()]
    action_pattern=re.compile(r'앉|걷|달리|이동|건네|받|읽|말하|대화|춤|\b(?:walk|run|move|give|catch|read|speak|dance)\b',re.I)
    return {'version':1,'sourceText':text,'status':'source_preserved_unverified',
            'people':hints['people'],'objects':requested_prop_counts(text),
            'dialogue':audit_dialogue_timing(text,1)['lines'],'camera':hints['cameraTransitions'],
            'actionOrder':[part for part in sentences if action_pattern.search(part)],
            'persistentState':hints['initialStates']+hints['preservation'],
            'assetIdentities':[{k:deepcopy(row[k]) for k in ('id','objectId','assetId','label') if k in row}
                               for row in _rows(assets) if isinstance(row,dict)],
            'policy':'source_is_authoritative; extraction_is_partial_not_semantic_certification','aiCalls':0}


def audit_source_inventory(source_record, design, runtime=None):
    """Compare literal catalog/count evidence separately from authored requirements."""
    from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.scene_props import CATALOG,scene_prop_parts
    subjects=_rows((design or {}).get('subjects'));checks=[]
    for kind,minimum in (source_record.get('objects') or {}).items():
        if kind not in CATALOG:continue
        ids=[r.get('id') for r in subjects if isinstance(r,dict) and r.get('kind')=='prop'
             and scene_prop_parts(r.get('label'))==CATALOG[kind][1]]
        checks.append({'kind':'source_object_count','objectType':kind,'requiredCount':minimum,
                       'candidateObjectIds':ids,'candidateCount':len(ids),
                       'validationStatus':'candidate_present' if len(ids)>=minimum else 'missing_in_candidate',
                       'executionConfirmed':False})
    count=len(source_record.get('people') or [])
    if count:
        people=[r.get('id') for r in subjects if isinstance(r,dict) and r.get('kind')=='human']
        checks.append({'kind':'source_cast_minimum','requiredCount':count,'candidateObjectIds':people,
                       'candidateCount':len(people),'validationStatus':'candidate_present' if len(people)>=count else 'missing_in_candidate',
                       'identityStatus':'not_inferred_from_geometry','executionConfirmed':False})
    return {'checks':checks,'status':'needs_restore' if any(r['validationStatus']=='missing_in_candidate' for r in checks)
            else 'candidate_checked_not_executed','semanticCoverage':'partial','aiCalls':0}
