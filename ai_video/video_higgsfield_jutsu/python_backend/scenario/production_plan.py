"""Meaning-only scenario design, distinct from editable presentation prose."""
from copy import deepcopy
import re
import hashlib
from decimal import Decimal, InvalidOperation


def obj(properties):
    return {'type': 'object', 'properties': properties, 'required': list(properties), 'additionalProperties': False}


def array(items):
    return {'type': 'array', 'items': items}


TEXT = {'type': 'string'}
TEXTS = array(TEXT)
PLAN_SCHEMA = obj({
    'description': TEXT,
    'objects': array(obj({'id': TEXT, 'label': TEXT, 'kind': TEXT, 'role': TEXT,
                          'source': {'type': 'string', 'enum': ['explicit', 'inferred']},
                          'assetRefs': TEXTS,
                          'initialState': obj({'posture': TEXT, 'location': TEXT, 'direction': TEXT, 'holding': TEXTS})})),
    'relations': array(obj({'subject': TEXT, 'target': TEXT, 'meaning': TEXT,
                            'source': {'type': 'string', 'enum': ['explicit', 'inferred']}})),
    'continuity': TEXTS,
    'segments': array(obj({'id': TEXT, 'sceneId': TEXT, 'intent': TEXT,
                           'actions': array(obj({'subject': TEXT, 'action': TEXT, 'target': {'type': ['string', 'null']}})),
                           'stateChanges': TEXTS,
                           'camera': obj({'subjects': TEXTS, 'direction': TEXT, 'framing': TEXT, 'movement': TEXT, 'transition': TEXT}),
                           'dialogue': array(obj({'speaker': TEXT, 'text': TEXT}))})),
    'requirements': TEXTS, 'finalDetails': TEXTS, 'assumptions': TEXTS, 'unresolved': TEXTS,
})


def _validate(value, schema, path='$'):
    types = schema['type'] if isinstance(schema['type'], list) else [schema['type']]
    matches = {'object': isinstance(value, dict), 'array': isinstance(value, list),
               'string': isinstance(value, str), 'null': value is None}
    if not any(matches[kind] for kind in types):
        raise ValueError(path + ': 자료형이 올바르지 않습니다.')
    if 'enum' in schema and value not in schema['enum']:
        raise ValueError(path + ': 허용되지 않은 값입니다.')
    if isinstance(value, dict):
        properties = schema['properties']
        if set(value) != set(properties):
            raise ValueError(path + ': 필수 항목 누락 또는 지원하지 않는 항목입니다.')
        for key, item in value.items():
            _validate(item, properties[key], path + '.' + key)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _validate(item, schema['items'], f'{path}[{index}]')


def normalize_production_plan(value):
    _validate(value, PLAN_SCHEMA)
    plan = deepcopy(value)
    for field in ('objects', 'segments'):
        ids = [item['id'] for item in plan[field]]
        if any(not ident.strip() for ident in ids) or len(set(ids)) != len(ids):
            raise ValueError(field + ': 객체·구간 ID가 비었거나 중복되었습니다.')
    return plan


def normalize_semantic_candidate(value, *, source='', registered_assets=None, validate_references=True):
    """Repair unambiguous structure, then normalize and check references."""
    prepared, integrity = _repair_semantic_fields(value, source=source, registered_assets=registered_assets)
    result, audit = _normalize_semantic_shape(prepared, source=source)
    audit['changes'] = integrity['changes'] + audit['changes']
    audit['inventory'] = {
        'stage': 'after_field_relocation_before_schema_projection',
        'objectsBefore': len(prepared.get('objects') or []), 'objectsAfter': len(result['objects']),
        'requirementsBefore': len(prepared.get('requirements') or []), 'requirementsAfter': len(result['requirements']),
        'stateChangesBefore': sum(len(s.get('stateChanges') or []) for s in prepared['segments']),
        'stateChangesAfter': sum(len(s.get('stateChanges') or []) for s in result['segments']),
    }
    audit['referenceIntegrity'] = _semantic_references(result)
    if validate_references and audit['referenceIntegrity']['unresolved']:
        error = ValueError('의미 설계 참조 무결성 오류: ' + str(audit['referenceIntegrity']['unresolved']))
        error.audit = audit
        raise error
    return result, audit


def _repair_semantic_fields(value, *, source, registered_assets):
    if not isinstance(value, dict):
        raise ValueError('의미 설계는 객체여야 합니다.')
    result = deepcopy(value)
    audit = {'changes': []}
    from ai_video.video_higgsfield_jutsu.python_backend.contracts.canonical_scene import camera_enum_value

    def move(owner, field, target, target_path, origin, *, scope=None):
        if field not in owner:
            return
        values = owner[field]
        if not isinstance(values, list):
            raise ValueError(origin + ': 배열 자료형을 확인하세요.')
        destination = target.setdefault(field, [])
        if not isinstance(destination, list):
            raise ValueError(target_path + ': 배열 자료형을 확인하세요.')
        for item in values:
            repaired = deepcopy(item)
            if scope is not None and isinstance(repaired, dict):
                # Nested requirements' beats refer to their containing segment's
                # phases, not other top-level segments. Original scope is audited.
                repaired['beats'] = [scope]
            if repaired not in destination:
                destination.append(repaired)
        owner.pop(field)
        audit['changes'].append({'path': origin, 'reason': 'misplaced_semantic_field_relocated',
                                  'destination': target_path, 'before': deepcopy(values),
                                  'after': deepcopy(destination)})

    segments = result.get('segments')
    if not isinstance(segments, list):
        raise ValueError('segments: 배열 자료형을 확인하세요.')
    for index, segment in enumerate(segments):
        if not isinstance(segment, dict):
            raise ValueError(f'segments[{index}]: 객체 자료형을 확인하세요.')
        def relocate(node, path):
            if isinstance(node, dict):
                move(node, 'requirements', result, '$.requirements', path + '.requirements', scope=index)
                if node is not segment:
                    move(node, 'stateChanges', segment, f'$.segments[{index}].stateChanges', path + '.stateChanges')
                for key, child in list(node.items()):
                    if key != 'stateChanges':
                        relocate(child, path + '.' + key)
            elif isinstance(node, list):
                for i, child in enumerate(node):
                    relocate(child, f'{path}[{i}]')
        relocate(segment, f'$.segments[{index}]')
        # Typed phase values are ordinals, not seconds. Ranking an out-of-range
        # or fractional ordinal preserves both ordering and simultaneity.
        phase_rows = []
        for a, action in enumerate(segment.get('actions') or []):
            components = action.get('action',{}).get('components',[]) if isinstance(action.get('action'),dict) else []
            phase_rows.extend((row,f'$.segments[{index}].actions[{a}].action.components[{i}].phase') for i,row in enumerate(components) if isinstance(row,dict) and 'phase' in row)
        phase_rows.extend((row,f'$.segments[{index}].camera.shots[{i}].phase') for i,row in enumerate((segment.get('camera') or {}).get('shots',[])) if isinstance(row,dict) and 'phase' in row)
        phase_rows.extend((row,f'$.segments[{index}].stateChanges[{i}].phase') for i,row in enumerate(segment.get('stateChanges') or []) if isinstance(row,dict) and 'phase' in row)
        try:
            numbers = [Decimal(str(row['phase'])) for row,_ in phase_rows if type(row['phase']) in (int,float,str)]
            if len(numbers)==len(phase_rows) and all(n.is_finite() for n in numbers):
                distinct=sorted(set(numbers))
                if len(distinct)<=16:
                    ranked=any(n!=n.to_integral_value() or not 0<=n<=15 for n in distinct)
                    mapping={n:i if ranked else int(n) for i,n in enumerate(distinct)}
                    for (row,path),n in zip(phase_rows,numbers):
                        after=mapping[n]
                        if type(row['phase']) is not int or row['phase']!=after:
                            before=row['phase'];row['phase']=after
                            audit['changes'].append({'path':path,'before':before,'after':after,
                                'reason':'ordinal_phase_normalized','unit':'ordinal_phase'})
        except (InvalidOperation,ValueError):
            pass  # Ambiguous phase units remain unresolved, never guessed.
        camera=segment.get('camera') or {}
        for offset,shot in enumerate(camera.get('shots') or [camera]):
            if not isinstance(shot,dict):continue
            for field in ('framing','movement','transition'):
                before=shot.get(field);after=camera_enum_value(field,before)
                if after!=before:
                    shot[field]=after
                    audit['changes'].append({'path':f'$.segments[{index}].camera[{offset}].{field}',
                        'before':before,'after':after,'reason':'camera_alias'})
    for i,row in enumerate(result.get('requirements') or []):
        if isinstance(row,dict) and row.get('kind')=='camera':
            before=row.get('value');after=before
            for field in ('framing','movement','transition'):
                after=camera_enum_value(field,after)
            if after!=before:
                row['value']=after
                audit['changes'].append({'path':f'$.requirements[{i}].value','before':before,'after':after,'reason':'camera_alias'})

    if 'stateChanges' in result:
        misplaced = result['stateChanges']
        if not isinstance(misplaced, list):
            raise ValueError('stateChanges: 배열 자료형을 확인하세요.')
        for i, row in enumerate(misplaced):
            ident = row.get('segmentId') if isinstance(row, dict) else None
            matches = [s for s in segments if s.get('id') == ident] if ident else segments if len(segments) == 1 else []
            if len(matches) != 1:
                raise ValueError(f'stateChanges[{i}]: 장면 범위를 확정할 수 없습니다. 원본은 보존했습니다.')
            change = deepcopy(row)
            change.pop('segmentId', None)
            destination = matches[0].setdefault('stateChanges', [])
            if change not in destination:
                destination.append(change)
            audit['changes'].append({'path': f'$.stateChanges[{i}]', 'before': deepcopy(row),
                'after': change, 'reason': 'misplaced_semantic_field_relocated', 'segmentId': matches[0].get('id')})
        result.pop('stateChanges')

    # Label references are an existing legacy representation. Resolve only
    # unique exact labels, preserving ambiguous names as unresolved references.
    objects = result.get('objects') or []
    if not isinstance(objects, list) or any(not isinstance(o, dict) for o in objects):
        raise ValueError('objects: 객체 배열이 필요합니다.')
    known_ids = {o.get('id') for o in objects if isinstance(o.get('id'), str)}
    # Global environment states are typed contexts, not physical object IDs.
    for index, segment in enumerate(segments):
        for offset, change in enumerate(segment.get('stateChanges') or []):
            if (isinstance(change,dict) and change.get('property') in ('lighting','scene')
                    and change.get('subject') in ('scene','environment','world','ambient')
                    and change['subject'] not in known_ids):
                before = change['subject']
                change['subject'] = None
                audit['changes'].append({'path':f'$.segments[{index}].stateChanges[{offset}].subject',
                    'before':before,'after':None,'reason':'environment_state_reference_normalized',
                    'referenceType':'environment_context'})
    # Restore only an unambiguous catalog noun which is independently present
    # in the source. No unknown human, identity, placement or asset is guessed.
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.object_union import requested_prop_counts
    from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.scene_props import CATALOG
    counts = requested_prop_counts(source)
    missing = set()
    def collect_refs(node):
        if isinstance(node,dict):
            for key,value in node.items():
                refs = value if key in ('subjects','holding') and isinstance(value,list) else [value] if key in ('subject','target','speaker') else []
                missing.update(ref for ref in refs if isinstance(ref,str) and ref not in known_ids and ref!='camera')
                collect_refs(value)
        elif isinstance(node,list):
            for child in node:collect_refs(child)
    collect_refs(result)
    catalog_refs = {}
    for ref in sorted(missing):
        noun = re.sub(r'[_-][0-9]+$', '', ref).casefold()
        matches = [key for key,(aliases,_) in CATALOG.items()
                   if noun in [key.casefold(), *(a.casefold() for a in aliases)] and counts.get(key,0)>0]
        if len(matches)==1:
            catalog_refs.setdefault(matches[0],[]).append(ref)
    for kind, refs in catalog_refs.items():
        if len(refs)!=1:
            continue
        aliases = CATALOG[kind][0]
        matches = [o for o in objects if any(
            re.search(r'(?<![A-Za-z])'+re.escape(alias)+r'(?![A-Za-z])',str(o.get('label','')),re.I)
            if alias.isascii() else alias in str(o.get('label','')) for alias in aliases)]
        if matches:
            continue  # The existing unique-label resolver owns these links.
        ref = refs[0]
        restored = {'id':ref,'label':kind,'kind':'prop','role':'environment','source':'explicit',
            'assetRefs':[],'initialState':{'posture':'unchanged',
                'location':{'relation':'none','target':None,'description':''},
                'direction':{'type':'unchanged','target':None,'description':''},'holding':[]}}
        objects.append(restored)
        known_ids.add(ref)
        audit['changes'].append({'path':'$.objects','reason':'source_catalog_reference_restored',
            'objectId':ref,'catalogKind':kind,'sourceConfirmed':True,'after':deepcopy(restored)})
    labels = {}
    for obj in objects:
        if isinstance(obj.get('label'), str) and isinstance(obj.get('id'), str):
            labels.setdefault(obj['label'], []).append(obj['id'])
    def reference(value, path):
        if isinstance(value, str) and value not in known_ids and value != 'camera' and len(labels.get(value, [])) == 1:
            resolved = labels[value][0]
            audit['changes'].append({'path': path, 'before': value, 'after': resolved, 'reason': 'unique_label_reference_resolved'})
            return resolved
        return value
    def visit(node, path):
        if isinstance(node, dict):
            for key, item in node.items():
                here = path + '.' + key
                if key in ('subject', 'target', 'speaker'):
                    node[key] = reference(item, here)
                elif key in ('subjects', 'holding') and isinstance(item, list):
                    node[key] = [reference(v, f'{here}[{i}]') for i, v in enumerate(item)]
                visit(node[key], here)
        elif isinstance(node, list):
            for i, item in enumerate(node):
                visit(item, f'{path}[{i}]')
    visit(result, '$')

    if registered_assets is not None:
        known = set()
        for asset in registered_assets:
            if isinstance(asset, str):
                known.add(asset)
            elif isinstance(asset, dict):
                known.update(asset[k] for k in ('id', 'assetId') if isinstance(asset.get(k), str))
        for i, obj in enumerate(result.get('objects') or []):
            refs = obj.get('assetRefs', [])
            if not isinstance(refs, list):
                raise ValueError(f'objects[{i}].assetRefs: 배열 자료형을 확인하세요.')
            for ref in refs:
                if not isinstance(ref, str):
                    raise ValueError(f'objects[{i}].assetRefs: 문자열 참조가 필요합니다.')
                if ref not in known:
                    audit['changes'].append({'path': f'$.objects[{i}].assetRefs',
                        'reason': 'unregistered_asset_reference_removed', 'before': ref, 'after': None,
                        'objectId': obj.get('id'), 'objectRetained': True})
            obj['assetRefs'] = [ref for ref in refs if ref in known]

    # Reuse the same source-grounded scene-boundary policy as the legacy compiler.
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_state import verified_scene_change
    current = segments[0].get('sceneId') if segments else None
    for i, segment in enumerate(segments):
        proposed = segment.get('sceneId')
        if not proposed or not current:
            current = proposed or current
            continue
        quotes = [segment.get('intent', '')] + [c.get('sourceQuote', '') for c in segment.get('stateChanges') or [] if isinstance(c, dict) and c.get('property') == 'scene']
        if any(verified_scene_change(proposed, quote, source) or verified_scene_change(proposed, quote, quote) for quote in quotes):
            current = proposed
            if not any(verified_scene_change(proposed, quote, source) for quote in quotes):
                audit['changes'].append({'path': f'$.segments[{i}].sceneId', 'after': proposed,
                    'reason': 'declared_scene_boundary_preserved', 'sourceConfirmed': False})
        elif proposed != current:
            segment['sceneId'] = current
            audit['changes'].append({'path': f'$.segments[{i}].sceneId', 'before': proposed, 'after': current,
                                     'reason': 'same_space_scene_id_normalized'})
    return result, audit


def _semantic_references(plan):
    ids = {row['id'] for row in plan['objects']}
    unresolved = []
    requirements = [row for row in plan.get('requirements') or [] if isinstance(row, dict) and row.get('id')]
    for i, row in enumerate(requirements):
        if any(other['id'] == row['id'] for other in requirements[:i]):
            unresolved.append({'path': '$.requirements', 'reference': row['id'], 'reason': 'duplicate_requirement_id'})
    def visit(node, path):
        if isinstance(node, dict):
            for key, value in node.items():
                here = path + '.' + key
                refs = value if key in ('subjects', 'holding') and isinstance(value, list) else [value] if key in ('subject', 'target', 'speaker') else []
                for ref in refs:
                    if ref is not None and (not isinstance(ref, str) or ref not in ids and ref != 'camera'):
                        unresolved.append({'path': here, 'reference': deepcopy(ref), 'reason': 'unknown_object_reference'})
                visit(value, here)
        elif isinstance(node, list):
            for i, value in enumerate(node):
                visit(value, f'{path}[{i}]')
    visit(plan, '$')
    return {'passed': not unresolved, 'objectIds': sorted(ids), 'unresolved': unresolved, 'aiCalls': 0}


def _normalize_semantic_shape(value, *, source=''):
    """Complete presentation defaults, never invent missing core identities."""
    from .structured_meaning import is_structured
    if isinstance(value,dict) and is_structured(value):
        # Use the legacy shape completer for shared metadata, preserving typed
        # leaves verbatim. They are reference/capability-checked by the compiler.
        compatible=deepcopy(value)
        for segment in compatible.get('segments',[]):
            for action in segment.get('actions',[]):
                if isinstance(action.get('action'),dict) and 'components' in action['action']:action['action']='idle'
            if 'shots' in (segment.get('camera') or {}):
                segment['camera']={'subjects':[],'direction':'front','framing':'full','movement':'locked','transition':'cut'}
            segment['stateChanges']=[]
        original_requirements=deepcopy(value.get('requirements') or [])
        compatible['requirements']=[]
        result,audit=_normalize_semantic_shape(compatible,source=source)
        for before,after in zip(value.get('segments',[]),result['segments']):
            after['actions']=deepcopy(before.get('actions') or [])
            if 'shots' in (before.get('camera') or {}):after['camera']=deepcopy(before['camera'])
            after['stateChanges']=deepcopy(before.get('stateChanges') or [])
        result['requirements']=original_requirements
        audit['representation']='typed_capabilities_v1'
        return result,audit
    if not isinstance(value,dict):raise ValueError('의미 설계는 객체여야 합니다.')
    result=deepcopy(value);audit={'changes':[],'aiCalls':0,'executionConfirmed':False}
    def complete(row,schema,path):
        if not isinstance(row,dict):raise ValueError(path+': 객체 자료형을 확인하세요.')
        props=schema['properties']
        for name,spec in props.items():
            here=path+'.'+name
            core=name in ('objects','segments','id','kind','subject','meaning','action','speaker','text')
            nullable=isinstance(spec['type'],list) and 'null' in spec['type']
            if name in row and row[name] is None and not core and not nullable:
                row.pop(name)
                audit['changes'].append({'path':here,'reason':'empty_optional_semantic_field'})
            if name not in row:
                if core:
                    raise ValueError(here+': 핵심 의미 필드 누락')
                if spec['type']=='array':default=[]
                elif spec['type']=='object':default={}
                elif isinstance(spec['type'],list) and 'null' in spec['type']:default=None
                else:default='inferred' if name=='source' else str(source) if path=='$' and name=='description' else ''
                row[name]=deepcopy(default)
                audit['changes'].append({'path':here,'reason':'python_semantic_default','after':deepcopy(default)})
            child=row[name]
            if spec['type']=='object':complete(child,spec,here)
            elif spec['type']=='array':
                if not isinstance(child,list):raise ValueError(here+': 배열 자료형을 확인하세요.')
                if spec['items']['type']=='object':
                    for i,item in enumerate(child):complete(item,spec['items'],f'{here}[{i}]')
        for name in set(row)-set(props):
            audit['changes'].append({'path':path+'.'+name,'reason':
                'directing_annotation_preserved' if re.fullmatch(r'\$\.segments\[\d+\]',path) and name in ('title','emotions','sound','continuity')
                else 'execution_or_extra_field_excluded_from_meaning', 'before':deepcopy(row[name]),
                'retainedInRawResponse':True})
        return {name:row[name] for name in props}
    # Recursion mutates only a copy; strip extra fields without touching the raw response.
    def project(row,schema):
        if schema['type']=='object':return {k:project(row[k],s) for k,s in schema['properties'].items()}
        if schema['type']=='array':return [project(x,schema['items']) for x in row]
        return row
    complete(result,PLAN_SCHEMA,'$')
    result=project(result,PLAN_SCHEMA)
    def validate_candidate(item,schema,path):
        # Existing semantic type/description pairs and explicit state-change
        # objects remain supported; these are interpreted by the same compiler.
        semantic_path=re.search(r'\.(?:kind|posture|location|direction|action|meaning|framing|movement|transition)$|\.(?:stateChanges|requirements)\[\d+\]$',path)
        if schema['type']=='string' and isinstance(item,dict) and semantic_path:
            if not item:raise ValueError(path+': 의미 정보가 비어 있습니다.')
            return
        if schema['type']=='object' and isinstance(item,dict):
            for key,child in schema['properties'].items():validate_candidate(item[key],child,path+'.'+key)
        elif schema['type']=='array' and isinstance(item,list):
            for i,child in enumerate(item):validate_candidate(child,schema['items'],f'{path}[{i}]')
        else:_validate(item,schema,path)
    validate_candidate(result,PLAN_SCHEMA,'$')
    for field in ('objects','segments'):
        ids=[row['id'] for row in result[field]]
        if any(not ident.strip() for ident in ids) or len(set(ids))!=len(ids):raise ValueError(field+': 객체·구간 ID 누락·중복')
    if not result['objects'] or not result['segments']:raise ValueError('핵심 객체와 장면 구간이 필요합니다.')
    if any(not meaning_text(obj['kind']).strip() for obj in result['objects']):raise ValueError('objects.kind: 핵심 객체 유형 누락')
    # Preserve optional directing detail from the common scenario through the
    # existing compiler, without making it mandatory for older saved designs.
    for original, segment in zip(value.get('segments', []), result['segments']):
        for field in ('title', 'emotions', 'sound', 'continuity'):
            if field in original:
                segment[field] = deepcopy(original[field])
    return result,audit


def meaning_text(value):
    """Accept legacy prose and common type/description pairs without losing prose."""
    if isinstance(value, dict):
        return ' '.join(str(value.get(k) or '') for k in ('type', 'description', 'meaning')).strip()
    return str(value or '')


def semantic_actor_kind(value):
    """Whole actor taxonomy, excluding components and substring coincidences."""
    value = value.get('type', value) if isinstance(value, dict) else value
    text = re.sub(r'[_-]+', ' ', meaning_text(value)).lower()
    if re.search(r'\b(?:part|component|bodypart|limb|appendage|accessory)\b|부위|부속|신체\s*일부',text):
        return False
    return bool(re.search(r'\b(?:person|human|character|man|woman|male|female)\b|사람|인물|캐릭터|남성|여성',text))


def semantic_action(value):
    from ai_video.video_higgsfield_jutsu.python_backend.contracts.scene_contract import ACTIONS
    if isinstance(value, dict) and value.get('type') in ACTIONS:
        return value['type']
    text = meaning_text(value).lower().strip()
    if text in ACTIONS:
        return text
    for pattern, action in (
        (r'손.*흔|wave', 'wave'), (r'박수|clap', 'clap'),
        (r'달리|뛰어|running|\brun\b', 'run'), (r'걷|걸어|walking|\bwalk\b', 'walk'),
        (r'날아|비행|\bfly', 'fly'), (r'이동|움직여|\bmove\b', 'move'),
        (r'앉|착석|\bsit', 'sit'), (r'일어서|기립|stand up', 'idle'),
        (r'점프|도약|jump', 'jump'), (r'춤|댄스|군무|dance', 'dance'),
        (r'가리|point', 'point'), (r'돌아|회전|\bturn\b', 'turn'),
        (r'말|대화|노래|발언|인사|sing|speak|talk|greet', 'speak'),
        (r'들고|소지|holding|\bhold\b', 'hold'),
        (r'서있|서 있|대기|정지|idle|standing|고정', 'idle'),
    ):
        if re.search(pattern, text):
            return action
    return None


def semantic_camera(value, *, audit=None, previous=None):
    """Python owns numeric defaults. Prose remains in the semantic source."""
    camera = value or {}
    framing = meaning_text(camera.get('framing')).lower()
    movement = meaning_text(camera.get('movement')).lower()
    direction = meaning_text(camera.get('direction')).lower()
    frame = next((key for key, pattern in (
        ('close', r'close|클로즈|얼굴'), ('medium', r'medium|미디엄|상반신|바스트|bust'),
        ('wide', r'wide|와이드|넓'), ('full', r'full|풀|전신')) if re.search(pattern, framing)), 'full')
    motion = next((key for key, pattern in (
        ('locked', r'locked|고정|정지'), ('orbit', r'orbit|오빗|반원|궤도'),
        ('pull', r'pull|후퇴|뒤로'), ('push', r'push|전진|접근|줌인|zoom.?in'),
        ('track', r'track|추적|트래킹'), ('pan', r'pan|패닝|좌우')) if re.search(pattern, movement)), None)
    if motion is None:
        if movement and audit is not None:
            report={'operation':'camera','instruction':movement,'status':'unimplemented','executionConfirmed':False,
                    'reason':'legacy_unstructured_camera','fallback':'retain_previous_camera' if previous else 'static_proxy_anchor'}
            audit.setdefault('capabilities',[]).append(report)
            audit['deferredExpressions'].append({**report,'representation':'legacy_camera','status':'deferred_to_video_model'})
        motion=(previous or {}).get('movement','locked')
    azimuth = 180 if re.search(r'후면|뒤에서|rear|back view', direction) else (
        (-90 if re.search(r'왼|left', direction) else 90) if re.search(r'측면|옆|side', direction) else 0)
    return {'scope': 'all', 'framing': frame, 'movement': motion,
            'azimuth': azimuth, 'end_azimuth': azimuth + (120 if motion == 'orbit' else 0),
            'elevation': 10, 'transition': 'continuous' if re.search(r'연속|continuous', meaning_text(camera.get('transition')), re.I) else 'cut',
            'directionEvidence': meaning_text(camera.get('direction')) if azimuth else None}


def semantic_relation(value):
    if isinstance(value, dict) and value.get('type') in ('ownership','containment','physical','spatial','social','direction','action'):
        return value['type']
    text = meaning_text(value).lower()
    for category, pattern in (
        ('ownership', r'소유|소지|들고|holding|held_by|owns'),
        ('containment', r'내부|안에|탑승|inside|contain'),
        ('physical', r'접촉|부착|지지|supported_by|attached_to|touching'),
        ('spatial', r'왼쪽|오른쪽|앞에|뒤에|위에|위치|left_of|right_of|behind|in_front_of'),
        ('social', r'동료|친구|함께|동시|colleague|together|social'),
        ('direction', r'카메라|촬영|camera|framing'),
        ('action', r'따라|추종|행동|follow|action'),
    ):
        if re.search(pattern, text):
            return category
    return 'semantic_only'


def prepare_semantic_plan(context, *, latest='', previous=None):
    """Keep the immutable draft separate from edits and unresolved partial patches."""
    plan = deepcopy(previous or context.get('plan') or {})
    audit = {'version': 1, 'source': 'scenarioProduction.plan', 'aiCalls': 0, 'changes': [],
             'deferredExpressions': [], 'unresolved': [], 'relations': [], 'dialogue': []}
    if not isinstance(plan.get('objects'), list) or not plan['objects'] or not isinstance(plan.get('segments'), list) or not plan['segments']:
        raise ValueError('의미 설계의 핵심 객체·구간 정보가 없습니다. 원본 설계는 보존했습니다.')
    for key in ('relations', 'continuity', 'requirements', 'finalDetails', 'assumptions', 'unresolved'):
        plan.setdefault(key, [])
    # A changed presentation card is a semantic override, not another full design.
    baseline = context.get('displayBaseline') or []
    edits = []
    for index, card in enumerate(context.get('displayOverrides') or []):
        if index < len(baseline) and card == baseline[index]:
            continue
        edits.append((index, str(card.get('prompt') or card.get('description') or ''), 'displayOverrides'))
    if str(latest or '').strip():
        edits.append((None, str(latest).strip(), 'latestRequest'))
    for index, text, source in edits:
        segments = plan['segments'] if index is None else plan['segments'][index:index+1]
        handled = False
        from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_revision import camera_edit_fields
        camera_fields=camera_edit_fields(text)
        if camera_fields:
            for segment in segments:
                # Keep meaning fields, not execution-only numeric flags, in the draft.
                camera=segment.setdefault('camera', {})
                if isinstance(camera.get('shots'),list):
                    for shot in camera['shots']:
                        for key in ('movement','framing','transition'):
                            if key in camera_fields:shot[key]=camera_fields[key]
                        if 'azimuth' in camera_fields:
                            direction={0:'front',90:'right',-90:'left',180:'rear'}.get(camera_fields['azimuth'])
                            if direction:shot.update(direction=direction,directionSource='explicit',sourceQuote=text)
                    continue
                for key in ('movement','framing','transition'):
                    if key in camera_fields:camera[key]=camera_fields[key]
                if 'azimuth' in camera_fields:camera['direction']=text
            handled = bool(segments)
            if 'lens' in camera_fields:handled=False  # numeric source constraints use the existing execution gate
        elif source == 'displayOverrides' and len(segments) == 1:
            action = semantic_action(text)
            original = segments[0].get('actions') or []
            # No identity guessing for a multi-actor edited card.
            if action and len(original) == 1 and re.search(r'제자리|손.*흔', text):
                original[0]['action'] = action
                segments[0]['intent'] = text
                handled = True
        audit['changes'].append({'source': source, 'segment': index, 'text': text, 'status': 'python_applied' if handled else 'needs_semantic_patch'})
        if not handled:
            audit['unresolved'].append({'kind': 'edit', 'segment': index, 'source': text})
    return plan, audit


def restore_source_dialogue(plan, source, duration):
    """Restore literal speech independently of authored dialogue, never invent text."""
    from ai_video.video_higgsfield_jutsu.python_backend.contracts.requirement_ledger import audit_dialogue_timing
    record=audit_dialogue_timing(source,duration)
    record['restored']=[];record['unresolved']=[]
    if not record['lines']:return plan,record
    result=deepcopy(plan);segments=result['segments'];assigned=[]
    headings=list(re.finditer(r'(?m)^\s*(?:#{1,6}\s*)?([0-9]{1,2})\s*[.．]',str(source)))
    counts=[len(row.get('dialogue') or []) for row in segments]
    slots=[index for index,count in enumerate(counts) for _ in range(count)]
    for ordinal,line in enumerate(record['lines']):
        matches=[]
        for obj in result['objects']:
            aliases=[obj['id'],obj.get('label','')];label=' '.join(aliases).lower()
            if re.search(r'female|woman|여성|여자',label):aliases+=['여성','여자']
            elif re.search(r'\bmale\b|\bman\b|남성|남자',label):aliases+=['남성','남자']
            if line['speaker'] in aliases:matches.append(obj['id'])
        previous=[head for head in headings if head.start()<line['sourceSpan'][0]]
        index=int(previous[-1][1])-1 if previous else slots[ordinal] if len(slots)==len(record['lines']) else 0 if len(segments)==1 else None
        if len(matches)!=1 or index is None or not 0<=index<len(segments):
            record['unresolved'].append({'speaker':line['speaker'],'text':line['text'],'reason':'speaker_or_segment_not_unambiguous'})
            continue
        assigned.append((index,{'speaker':matches[0],'text':line['text']}))
    if record['unresolved']:
        record['policy']='source_preserved_for_final_direction_without_guessed_timing'
        return plan,record
    for segment in segments:segment['dialogue']=[]
    for index,line in assigned:
        segments[index]['dialogue'].append(line);record['restored'].append({'segment':index,**deepcopy(line)})
    return result,record


def semantic_direction(plan, audit, *, baseline=None, reference_camera=None):
    """Compile meaning into the existing direction contract, never model-written code."""
    from .structured_meaning import is_structured,compile_meaning
    if is_structured(plan):
        return compile_meaning(plan,audit,semantic_direction,baseline=baseline,reference_camera=reference_camera)
    from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.scene_props import CATALOG, scene_prop_parts
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.prop_layout import default_prop_spec
    from ai_video.video_higgsfield_jutsu.python_backend.contracts.scene_contract import action_channel
    objects = plan['objects']
    identifiers = [row.get('id') for row in objects]
    if any(not isinstance(ident, str) or not ident.strip() for ident in identifiers) or len(set(identifiers)) != len(identifiers):
        raise ValueError('의미 설계 객체 ID 누락·중복: 객체 정체성을 임의로 추정하지 않았습니다.')
    id_map = {ident: ident if re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,47}', ident) else 'obj_' + hashlib.sha256(ident.encode()).hexdigest()[:20] for ident in identifiers}
    audit['objectIds'] = id_map
    subjects, states, postures = [], {}, {}
    actors = [row for row in objects if semantic_actor_kind(row.get('kind'))]
    for index, row in enumerate(objects):
        ident = id_map[row['id']]
        kind_text = meaning_text(row.get('kind')).lower()
        kind = 'human' if row in actors else 'bird' if re.search(r'bird|조류|새$', kind_text) else 'quadruped' if re.search(r'quadruped|animal|동물', kind_text) else 'prop'
        initial = row.get('initialState') or {}
        location = meaning_text(initial.get('location'))
        x = (actors.index(row) - (len(actors)-1)/2)*1.5 if row in actors else index*1.5
        # Initial frontal view looks from +Y: screen-left is world +X.
        if re.search(r'왼쪽|\bleft\b', location, re.I): x = max(.75, abs(x))
        if re.search(r'오른쪽|\bright\b', location, re.I): x = -max(.75, abs(x))
        position = [x, 0 if kind != 'prop' else 1.5, 0]
        size, color = [1, 1, 1], [.5, .5, .5]
        if kind == 'prop':
            parts = scene_prop_parts(row.get('label', ''))
            catalog = next((key for key, (_, geometry) in CATALOG.items() if parts and parts == geometry), None)
            if catalog: size, color = default_prop_spec(catalog)
            else: size = [.7, .7, .9]
            # A set/background proxy stays behind the cast and out of the front camera.
            if re.search(r'environment|background|배경|환경', kind_text): position = [0, 0 if catalog == 'stage' else -3, 0]
        yaw = 180 if re.search(r'후면|뒤|rear', meaning_text(initial.get('direction')), re.I) else 0
        subject = dict(id=ident, label=row.get('label') or row['id'], kind=kind, shape='box' if kind == 'prop' else 'sphere',
                       size=size, color=color, position=position, yaw=yaw)
        subjects.append(subject);states[ident] = dict(position=subject['position'][:], yaw=subject['yaw'])
        postures[ident] = 'sit' if re.search(r'앉|착석|seated|sitting', meaning_text(initial.get('posture')), re.I) else None
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_revision import reuse_subject_geometry
    original_view=((baseline or {}).get('scenes') or [{}])[0].get('camera') or reference_camera or semantic_camera(plan['segments'][0].get('camera'))
    subjects,geometry_reuse=reuse_subject_geometry(subjects,baseline,original_view,
        locations={id_map[row['id']]:meaning_text((row.get('initialState') or {}).get('location')) for row in objects})
    audit['geometryReuse']=geometry_reuse
    states={row['id']:{'position':row['position'][:],'yaw':row['yaw']} for row in subjects}
    subject_map = {row['id']: row for row in subjects}
    def reference(value):
        if value in id_map: return id_map[value]
        matches = [row['id'] for row in objects if row.get('label') == value]
        return id_map[matches[0]] if len(matches) == 1 else None
    for row in objects:
        owner = id_map[row['id']]
        for held in (row.get('initialState') or {}).get('holding') or []:
            prop = reference(held)
            if prop and prop != owner and subject_map[prop]['kind'] == 'prop' and subject_map[owner]['kind'] == 'human':
                if subject_map[prop].get('heldBy') not in (None, owner):
                    raise ValueError('소품의 소유 관계가 충돌합니다: ' + str(held))
                subject_map[prop]['heldBy']=owner
            else:
                audit['unresolved'].append({'kind': 'ownership', 'objectId': row['id'], 'target': held})
    relations = []
    for row in plan.get('relations') or []:
        category = semantic_relation(row.get('meaning'))
        a, b = reference(row.get('subject')), reference(row.get('target'))
        audit['relations'].append({**deepcopy(row), 'category': category, 'executionRelation': False})
        if not a or not b or a == b:
            audit['unresolved'].append({'kind': 'relation_reference', 'relation': deepcopy(row)})
            continue
        text = meaning_text(row.get('meaning'))
        # Social or inferred physical implementation is not a mandatory constraint.
        if row.get('source')=='inferred' and category in ('physical','containment','ownership'):
            audit['deferredExpressions'].append({'instruction':text,'subjects':[a,b],
                'representation':'inferred_relation','status':'deferred_to_video_model','executionConfirmed':False})
            continue
        spatial = next((kind for kind, pattern in (('left_of', r'left_of|왼쪽'), ('right_of', r'right_of|오른쪽'),
                       ('behind', r'behind|뒤에'), ('in_front_of', r'in_front_of|앞에')) if re.search(pattern, text, re.I)), None)
        if category == 'spatial' and spatial:
            relations.append(dict(subject=a, target=b, kind=spatial, scope='initial', evidence=text, referenceFrame='screen'))
            audit['relations'][-1]['executionRelation'] = True
        elif category == 'ownership':
            owner, prop = (a, b) if subject_map[a]['kind'] == 'human' and subject_map[b]['kind'] == 'prop' else (b, a)
            if subject_map[owner]['kind'] == 'human' and subject_map[prop]['kind'] == 'prop' and subject_map[prop].get('heldBy') in (None, owner):
                subject_map[prop]['heldBy']=owner
                audit['relations'][-1]['executionRelation'] = True
            else:
                audit['unresolved'].append({'kind': 'ownership', 'relation': deepcopy(row)})
        elif category == 'spatial' and re.search(r'위|\bon\b', text, re.I) and subject_map[a]['kind'] == 'human' and scene_prop_parts(subject_map[b]['label']) == CATALOG['stage'][1]:
            from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_state import support_top
            support = subject_map[b]
            position = states[a]['position']
            if abs(position[0]-support['position'][0]) < support['size'][0]/2 and abs(position[1]-support['position'][1]) < support['size'][1]/2:
                position[2] = support_top(support)
                subject_map[a]['position'] = position[:]
                audit['changes'].append({'objectId':a, 'target':b, 'reason':'initial_surface_geometry', 'position':position[:]})
            audit['deferredExpressions'].append({'objects':[a,b], 'instruction':text,'representation':'initial_spatial_relation','status':'deferred_to_video_model','executionConfirmed':False})
        elif category not in ('social', 'direction'):
            audit['deferredExpressions'].append({'objects': [a,b], 'instruction': text, 'representation': 'semantic_relation', 'status': 'deferred_to_video_model', 'executionConfirmed': False})
    beats, focus = [], []
    ownership = {row['id']: row.get('heldBy') for row in subjects if row['kind'] == 'prop'}
    initial_postures = {ident for ident, posture in postures.items() if posture}
    audit['initialPostureSegments'] = []
    scene_id = str(plan['segments'][0].get('sceneId') or 'scene_1')
    for index, segment in enumerate(plan['segments']):
        changes = segment.get('stateChanges') or []
        state_actions = []
        from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_state import verified_scene_change
        boundary = meaning_text(segment.get('sceneChangeEvidence') or segment.get('intent'))
        if verified_scene_change(segment.get('sceneId'), boundary, boundary):
            scene_id = segment['sceneId']
        # A shot ID is not evidence of a location change. Preserve each original ID in audit.
        if changes:
            for change in changes:
                text = meaning_text(change)
                ident = reference(change.get('subject')) if isinstance(change, dict) else None
                if not ident:
                    matches = [id_map[obj['id']] for obj in objects if obj['id'] in text or (obj.get('label') and obj['label'] in text)]
                    ident = matches[0] if len(matches) == 1 else None
                applied = False
                if ident:
                    posture = meaning_text(change.get('posture')) if isinstance(change, dict) else text
                    if re.search(r'앉|착석|seated|sitting', posture, re.I): postures[ident] = 'sit'; applied = True
                    elif re.search(r'일어서|일어선|기립|stand(?:ing)?(?: up)?', posture, re.I):
                        postures[ident] = None; initial_postures.discard(ident); applied = True
                        state_actions.append({'subject':ident,'action':'idle','target':None})
                    if isinstance(change, dict) and 'holding' in change:
                        held = change['holding']
                        if isinstance(held, list) and all(reference(item) and subject_map[reference(item)]['kind'] == 'prop' for item in held):
                            held_ids = [reference(item) for item in held]
                            for prop, owner in list(ownership.items()):
                                if owner == ident and prop not in held_ids:
                                    state_actions.append({'subject':ident,'action':'release','target':prop}); ownership[prop] = None
                            for prop in held_ids:
                                if ownership.get(prop) not in (None, ident):
                                    audit['unresolved'].append({'kind':'ownership_transfer', 'segment': index, 'objectId':prop})
                                elif ownership.get(prop) != ident:
                                    state_actions.append({'subject':ident,'action':'pickup','target':prop}); ownership[prop] = ident
                            applied = True
                        else: audit['unresolved'].append({'kind': 'state_ownership', 'segment': index, 'change': deepcopy(change)})
                    # Authored coordinate variants need explicit units; prose never becomes arbitrary numbers.
                    position = change.get('position') if isinstance(change, dict) else None
                    if position is not None:
                        if change.get('positionUnit') in ('m','metres','meters') and isinstance(position,list) and len(position)==3 and all(type(v) in (int,float) for v in position) and position[2]>=0:
                            states[ident]['position'] = position[:]; applied = True
                            state_actions.append({'subject':ident,'action':'move','target':None,'position':position[:]})
                        else: audit['unresolved'].append({'kind': 'state_position_units', 'segment': index, 'change': deepcopy(change)})
                    elif re.search(r'이동|걸어|걷|\bmove\b|\bwalk\b', text, re.I):
                        directions = [('왼쪽|\bleft\b',0,1),('오른쪽|\bright\b',0,-1),('앞으로|\bforward\b',1,1),('뒤로|\bbackward\b',1,-1)]
                        matches = [(axis,sign) for pattern,axis,sign in directions if re.search(pattern,text,re.I)]
                        if len(matches)==1:
                            axis,sign=matches[0]; states[ident]['position'][axis]+=sign*1.5
                            state_actions.append({'subject':ident,'action':'move','target':None,'position':states[ident]['position'][:]})
                            applied=True
                evidence = text or str(change)
                from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_state import verified_scene_change
                if verified_scene_change(segment.get('sceneId'), evidence, evidence):
                    scene_id = segment['sceneId']
                audit['changes'].append({'segment': index, 'stateChange': deepcopy(change), 'status': 'python_applied' if applied else 'deferred'})
                audit['deferredExpressions'].append({'segment': index, 'instruction': evidence, 'representation': 'state_change', 'status': 'deferred_to_video_model', 'executionConfirmed': False})
        actions = []
        for row in [*state_actions, *(segment.get('actions') or [])]:
            ident = reference(row.get('subject'))
            target = reference(row.get('target')) if row.get('target') else None
            if not ident or (row.get('target') and not target and row.get('target') != 'camera'):
                audit['unresolved'].append({'kind': 'action_reference', 'segment': index, 'action': deepcopy(row)})
                continue
            original = meaning_text(row.get('action'))
            action = semantic_action(row.get('action'))
            if action is None:
                audit.setdefault('capabilities',[]).append({'objectId':ident,'segment':index,'instruction':original,
                    'status':'unimplemented','executionConfirmed':False,'reason':'legacy_unstructured_meaning'})
                audit['deferredExpressions'].append({'objectId': ident, 'segment': index, 'instruction': original, 'representation': 'minimal_action', 'status': 'deferred_to_video_model', 'executionConfirmed': False})
                continue
            state = states[ident]
            if action in ('walk', 'run', 'move', 'fly'):
                if 'position' in row:
                    destination = row['position'][:]
                elif target:
                    destination = states[target]['position'][:]
                    destination[0] -= .9
                else:
                    destination = state['position'][:]
                    destination[1] += 1.5
                state['position'] = destination
            if action == 'sit': postures[ident] = 'sit'
            elif action_channel(action) == 'movement' and action != 'idle': postures[ident] = None; initial_postures.discard(ident)
            if any(a['subject'] == ident and action_channel(a['action']) == action_channel(action) for a in actions):
                audit['deferredExpressions'].append({'objectId': ident, 'segment': index, 'instruction': original, 'representation': 'additional_action', 'status': 'deferred_to_video_model', 'executionConfirmed': False})
                continue
            actions.append(dict(subject=ident, action=action, target=target or ('camera' if row.get('target') == 'camera' else None),
                                position=state['position'][:], yaw=state['yaw'], role='speaker' if action == 'speak' else 'performer'))
        # Initial posture persists even when speaking, gesturing or looking elsewhere.
        for ident, posture in postures.items():
            if posture and not any(a['subject'] == ident and action_channel(a['action']) in ('movement','posture') for a in actions):
                actions.append(dict(subject=ident, action=posture, target=None, **deepcopy(states[ident]), role='performer'))
        audit['initialPostureSegments'].extend({'segment':index,'objectId':ident} for ident in initial_postures if any(a['subject']==ident and a['action']=='sit' for a in actions))
        if not actions:
            ident = next((s['id'] for s in subjects if s['kind'] != 'prop'), subjects[0]['id'])
            actions = [dict(subject=ident, action='idle', target=None, **deepcopy(states[ident]), role='observer')]
        camera = semantic_camera(segment.get('camera'),audit=audit,previous=beats[-1]['camera'] if beats else None)
        targets = [reference(ident) for ident in (segment.get('camera') or {}).get('subjects') or []]
        if any(target is None for target in targets):
            audit['unresolved'].append({'kind': 'camera_reference', 'segment': index})
        focus.append([t for t in targets if t] or [s['id'] for s in subjects if s['kind'] != 'prop'] or [subjects[0]['id']])
        beats.append(dict(card=index, purpose='performance', intent=segment.get('intent') or plan.get('description') or '장면 진행',
                          weight=1, seconds=None, actions=actions, camera=camera, sceneId=scene_id,
                          sceneChangeEvidence=(' '.join(meaning_text(c) for c in changes) or boundary) if scene_id != str(plan['segments'][0].get('sceneId') or 'scene_1') else None))
        audit['dialogue'].extend({'segment': index, **deepcopy(row)} for row in segment.get('dialogue') or [])
    audit['focus'] = focus
    audit['initialPostures'] = {id_map[row['id']]: 'sit' for row in objects if re.search(r'앉|착석|seated|sitting', meaning_text((row.get('initialState') or {}).get('posture')), re.I)}
    audit['effectivePlan'] = deepcopy(plan)
    audit['deferredExpressions'].extend({'instruction': meaning_text(detail), 'representation': 'final_direction', 'status': 'deferred_to_video_model', 'executionConfirmed': False} for detail in plan.get('finalDetails') or [])
    return dict(description=plan.get('description') or '의미 중심 시나리오', subjects=subjects, beats=beats,
                background=[.12,.14,.18], relations=relations,
                requirements=[deepcopy(r) if isinstance(r,dict) else {'id':f'semantic_{i}','kind':'setting','value':str(r),
                    'sourceQuote':str(r),'subjects':[],'beats':[],'stage':'final','purpose':'presentation','priority':'recommended'}
                    for i,r in enumerate(plan.get('requirements') or [])],
                spatialPlan={'environments': [],'paths': [],'motions': []})
