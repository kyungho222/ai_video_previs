"""Pure model-input section normalization; execution/source data are never changed."""
from copy import deepcopy


def project_direction_owners(common):
    """Assign source-backed duplicate findings to their existing direction owner.

    Work on a per-job copy. The caller retains the complete common selection,
    execution contract and diagnostic evidence; ambiguous findings stay intact.
    """
    result=deepcopy(common);changes=[];kept=[]
    actions=result.get('actions',[])
    scenes=(result.get('sceneFlow') or {}).get('scenes',[])
    for index,task in enumerate(result.get('unresolvedCore',[])):
        if not isinstance(task,dict) or task.get('completionTarget','final_video_model')!='final_video_model':
            kept.append(task);continue
        kind=task.get('kind');subjects=task.get('subjects',[]);destination=None
        if (kind=='contact' and set(task)<= {'kind','subjects','target','action','time','implementation','reason','completionTarget'}
                and task.get('reason')=='previs_contact_not_confirmed' and len(subjects)==1
                and task.get('implementation','unverified') in ('missing','mismatch','unverified','unknown')):
            matches=[i for i,a in enumerate(actions) if a.get('object')==subjects[0]
                and a.get('target')==task.get('target') and a.get('action')==task.get('action')
                and a.get('time')==task.get('time')]
            if len(matches)==1:
                action=actions[matches[0]];status=task.get('implementation','unverified')
                owned=action.get('completion',{})
                if 'previsContact' not in owned or owned['previsContact']==status:
                    action.setdefault('completion',{})['previsContact']=status
                    destination={'reason':'contact_owned_by_action','action':matches[0]}
        elif (kind=='action' and set(task)<= {'kind','subjects','value','detail','implementation','completionTarget'}
                and task.get('value') and isinstance(task.get('detail'),str)
                and task.get('implementation','unverified') in ('missing','mismatch','unverified','unknown')):
            matches=[i for i,a in enumerate(actions) if a.get('action')==task['value']
                and set(subjects)=={v for v in (a.get('object'),a.get('target')) if v}]
            if len(matches)==1:
                action=actions[matches[0]];owned=action.get('completion',{})
                payload={'intent':task['detail'],'previs':task.get('implementation','unverified')}
                if all(k not in owned or owned[k]==v for k,v in payload.items()):
                    action.setdefault('completion',{}).update(payload)
                    destination={'reason':'intent_owned_by_action','action':matches[0]}
        elif (kind=='scene_flow_endpoint_unconfirmed'
                and set(task)<= {'kind','scene','subject','target','status','reason','time','maximumError','completionTarget'}
                and task.get('status','unverified') in ('missing','mismatch','unverified','unknown')
                and type(task.get('scene')) is int and 0<=task['scene']<len(scenes)):
            scene=scenes[task['scene']];conditions=scene.get('conditions',[])
            matches=[c for c in conditions if c.get('object')==task.get('subject')
                and ('target' not in task or c.get('target')==task.get('target'))]
            if len(matches)==1 and task.get('reason') in (None,'ambiguous_flow_endpoint'):
                status=task.get('status','unverified')
                # Never downgrade an existing mismatch to a weaker uncertainty.
                if status=='mismatch' or matches[0].get('implementation') not in ('mismatch','missing'):
                    matches[0]['implementation']=status
                destination={'reason':'endpoint_owned_by_scene_flow','scene':task['scene']}
            elif (task.get('reason')=='explicit_discontinuity_requires_scene_transition'
                    and scene.get('mode') in ('location_change','time_jump')):
                owned=scene.setdefault('completion',{})
                if 'spaceTransition' not in owned or owned['spaceTransition']==task.get('status','unverified'):
                    owned['spaceTransition']=task.get('status','unverified')
                    destination={'reason':'transition_owned_by_scene_flow','scene':task['scene']}
        if destination:
            changes.append({'sourceIndex':index,**destination})
        else:kept.append(task)
    result['unresolvedCore']=kept
    return result,{'owners':{'actions':'key_actions','contacts':'key_actions',
        'sceneEndpoints':'scene_flow','camera':'camera','appearance':'appearance_timeline','dialogue':'voice_dialogue'},
        'changes':changes,'originalFindings':len(common.get('unresolvedCore',[])),
        'retainedUnresolvedFindings':len(kept),'originalPreserved':'selectedDirection',
        'additionalAiCalls':0}


def normalize_sections(sections):
    """Put the speech contract before visual prose without rewriting any source text."""
    names = [row['name'] for row in sections]
    if len(names) != len(set(names)):
        raise ValueError('Duplicate model prompt section names')
    priority = {'references': 0, 'voice_dialogue': 1, 'performance_notes': 2}
    return sorted(deepcopy(sections), key=lambda row: priority.get(row['name'], 3))


def cast_reference_summary(subjects, cast, bindings):
    """Distinguish registered characters from unverified execution-only human slots.

    Do not delete a role or infer an actor count from asset count. Unbound roles
    may be legitimate characters without assets and remain in execution data.
    """
    humans = {row['id'] for row in subjects if row.get('kind') == 'human'}
    characters = {row['character_id'] for row in cast}
    resolved = {ident for row in bindings if row.get('characterId') in characters
                for ident in row.get('objectIds', []) if ident in humans}
    unbound = sorted(humans - resolved)
    details = {'registeredCharacters': len(characters), 'boundExecutionHumans': sorted(resolved),
               'unboundExecutionHumans': unbound, 'executionHumanCandidates': len(humans),
               'sourceObjectsRemoved': False}
    if not unbound:
        text = (f'Cast: {len(humans)} people, including hidden/offscreen ones. '
                'Unresolved references use these slots; never add actors to resolve them.')
    else:
        text = (f'Registered characters: {len(characters)}; additional execution human slots are unverified. '
                'Use CAST ASSETS for registered roles. Keep source-required unbound roles; '
                'an unverified slot alone never authorizes another person, voice or narrator.')
    return text, details


def compact_delivery_sections(sections, *, profile=""):
    """Project verified source sections into the smaller provider payload."""
    import json
    from collections import Counter
    from .policy import compact_delivery_policy, compact_seedance_policy

    def encode(value):
        return json.dumps(value, ensure_ascii=False, separators=(',', ':'))

    compact = deepcopy(sections)
    structured = {'opening', 'key_actions', 'camera', 'scene_flow',
                  'state_continuity', 'appearance_timeline', 'unresolved_conflicts'}
    values = {}
    for row in compact:
        name = row['name']
        header, body = row['text'].split('\n', 1)
        if name in structured:
            values[name] = json.loads(body)
        elif name in ('common_policies', 'voice_dialogue'):
            policy = compact_delivery_policy(name, body)
            if profile in ('seedance', 'seedance-v2'):
                policy = compact_seedance_policy(name, body, policy).strip()
            row['text'] = header + '\n' + policy

    def project(value):
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                if profile in ('seedance', 'seedance-v2'):
                    if key in ('conditions', 'relations', 'appearanceStates') and item in ([], {}):
                        continue
                    if key == 'measuredMotion' and item == 'stationary in measured samples' and value.get('movement') == 'locked':
                        continue
                if key in ('evidence', 'measurementStatus', 'maximumError'):
                    continue
                if key == 'view' and item == 'preserve source camera path bend':
                    continue
                if key == 'completionRule' and isinstance(item, str) and item.startswith('FINAL MODEL COMPLETION:'):
                    item = ('Complete unresolvedCore and pending action/flow tasks. Keep confirmed windows, cuts, '
                            'actions and camera. Only for missing scenes redistribute provisional times in source '
                            'order; keep explicit times. sourceCards are zero-based. Keep cast and voice bindings.')
                if key == 'rule' and isinstance(item, str):
                    shortened = {
                        'Beats are action/dialogue milestones inside the CAMERA takes, not new shots.':
                            'Beats continue the same take and prior state. Apply only listed changes or explicit cuts.',
                        'States persist between listed events.':
                            'Persist states, prop contact, staging and timed action order/overlap.',
                        'Connect timed framing/view/motion checkpoints smoothly':
                            'Connect camera checkpoints smoothly; no resets or timing changes.',
                    }
                    item = next((v for prefix, v in shortened.items() if item.startswith(prefix)), item)
                if key == 'unresolvedCore':
                    def keep_task(row):
                        if row.get('kind') == 'vocal_mode_sequence_unresolved':
                            return False
                        detail = row.get('detail')
                        # The Seedance input has no use for a validator path and
                        # error message. Keep source-backed action and grip recovery.
                        return not (
                            profile in ('seedance', 'seedance-v2')
                            and row.get('kind') == 'unresolved_execution_input'
                            and row.get('reason') == 'python_validation_unmet'
                            and set(row) <= {'kind', 'reason', 'detail', 'implementation', 'completionTarget'}
                            and row.get('implementation') == 'unverified'
                            and row.get('completionTarget') == 'final_video_model'
                            and isinstance(detail, dict)
                            and set(detail) == {'path', 'message'}
                            and all(isinstance(value, str) for value in detail.values())
                        )
                    if isinstance(item, dict) and 'defaults' in item:
                        item = {**item, 'records': [row for row in item['records']
                            if keep_task({**item['defaults'], **row})]}
                    elif isinstance(item, list):
                        item = [row for row in item if keep_task(row)]
                result[key] = project(item)
            return result
        if isinstance(value, list):
            return [project(item) for item in value]
        return value

    projected = {name: project(value) for name, value in values.items()}
    opening = projected.get('opening', {}).get('objects', [])
    if isinstance(opening, dict):
        opening = [{**opening['defaults'], **row} for row in opening['records']]
    ids = list(dict.fromkeys(row['id'] for row in opening if isinstance(row.get('id'), str)))
    counts = Counter()

    def rewrite(value, aliases):
        if isinstance(value, str):
            counts[value] += 1
            return aliases.get(value, value)
        if isinstance(value, list):
            return [rewrite(item, aliases) for item in value]
        if isinstance(value, dict):
            return {key: rewrite(item, aliases) for key, item in value.items()}
        return value

    rewrite(projected, {})
    original = '\n'.join(row['text'] for row in sections)
    aliases = {}
    for index, ident in enumerate(ids, 1):
        alias = f'@{index}'
        if alias not in original and (len(ident) - len(alias)) * counts[ident] > len(ident) + 14:
            aliases[ident] = alias

    def pack(value):
        if isinstance(value, dict):
            return {key: pack(item) for key, item in value.items()}
        if isinstance(value, list):
            rows = [pack(item) for item in value]
            if len(rows) > 1 and all(isinstance(row, dict) for row in rows):
                columns = list(dict.fromkeys(key for row in rows for key in row))
                if columns:
                    missing = any(len(row) != len(columns) for row in rows)
                    has_null = any(item is None for row in rows for item in row.values())
                    if not missing or not has_null:
                        table = {'columns': columns, 'rows': [[row.get(key) for key in columns] for row in rows]}
                        if missing:
                            table['nullMeansOmitted'] = True
                        if len(encode(table)) < len(encode(rows)):
                            return table
            return rows
        return value

    uses_tables = False
    for row in compact:
        name = row['name']
        if name in projected:
            value = rewrite(projected[name], aliases)
            # Keep the opening object list in readable records.
            packed = pack(value) if name != 'opening' else value
            uses_tables |= packed != value
            row['text'] = row['text'].split('\n', 1)[0] + '\n' + encode(packed)
        elif name == 'references':
            if aliases:
                row['text'] += '\nObject aliases in visual sections: ' + encode({v:k for k,v in aliases.items()})
            row['text'] += '\nPreserve camera bends at pathChanges times.'
            short_refs = {
                'Structure is defined below; no motion-reference video is supplied.': '',
                'The starting image fixes the opening and connected setting: continue its actors and architecture, never fade it into a rebuilt duplicate scene. Weather alone does not relocate it; explicit moves/location changes remain allowed.':
                    'Continue opening actors and space; change location only as directed.',
                'IDs, headings and state labels are instructions, never on-screen text.':
                    'Do not display instruction labels.',
                'An objects list applies the same event to every listed object at its stated time.':
                    'Events apply to every listed object.',
                'SCOPED DEFAULTS: table defaults yield to record fields; no scope outside that table. States persist.':
                    'Records override local table defaults.',
                'Grouped actors retain original action times and overlap.': '',
                'viewDefaults apply only to measured views.': 'viewDefaults scope: measured views.',
            }
            lines = []
            for line in row['text'].splitlines():
                if line.startswith('Output ') and '; times are output seconds, already scaled.' in line:
                    line = line.split(';', 1)[0] + '; times in seconds. Sheets show asset views.'
                if line.startswith('Cast: ') and line.endswith('never add actors to resolve them.'):
                    line = line.split(', including hidden/offscreen ones.', 1)[0] + ' total, including offscreen.'
                if shortened := short_refs.get(line, line):
                    lines.append(shortened)
            row['text'] = '\n'.join(lines)
    if uses_tables:
        next(row for row in compact if row['name'] == 'references')['text'] += (
            '\nIn columns/rows tables, each row value matches its column in order.')

    if profile in ('seedance', 'seedance-v2'):
        compact = seedance_sections(compact)
    if profile == 'seedance-v2':
        compact = seedance_final_sections(compact)
    return compact


def seedance_sections(sections):
    """Use short lines for visual records while retaining uncommon fields."""
    import json

    def records(value):
        if isinstance(value, list):
            return value
        if 'defaults' in value:
            return [{**value['defaults'], **row} for row in records(value['records'])]
        return [{key: item for key, item in zip(value['columns'], row)
                 if item is not None or not value.get('nullMeansOmitted')}
                for row in value['rows']]

    def encode(value):
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        if isinstance(value, dict):
            return '{' + ','.join(encode(k) + ':' + encode(v) for k, v in value.items()) + '}'
        if isinstance(value, list):
            return '[' + ','.join(map(encode, value)) + ']'
        return json.dumps(value, ensure_ascii=False, separators=(',', ':'))

    def table(items, fields):
        lines = []
        for row in items:
            values = [row.get(key) for key in fields]
            extras = {key: value for key, value in row.items() if key not in fields}
            if extras:
                values.append(extras)
            while values and values[-1] is None:
                values.pop()
            lines.append(encode(values))
        return '/'.join(fields) + '/extras\n' + '\n'.join(lines)

    result = []
    for row in sections:
        name = row['name']
        header, body = row['text'].split('\n', 1)
        if name == 'references':
            lines = []
            for line in body.splitlines():
                if line.startswith('Registered characters:') and 'additional execution human slots are unverified' in line:
                    line = '등록 및 원본 지정 배역만 등장.'
                if line.startswith('Object aliases in visual sections: '):
                    line = line.replace('Object aliases in visual sections: ', 'Visual IDs: ', 1)
                if line == 'In columns/rows tables, each row value matches its column in order.':
                    line = '행 값은 열 순서대로.'
                line = {
                    'Do not display instruction labels.': '지시 라벨은 화면에 표시하지 않는다.',
                    'Records override local table defaults.': '개별 값이 기본값보다 우선.',
                    'viewDefaults scope: measured views.': 'viewDefaults는 측정 구도에 적용.',
                    'Preserve camera bends at pathChanges times.': 'pathChanges 시점의 카메라 방향 전환 유지.',
                    'Continue opening actors and space; change location only as directed.': '첫 구도·인물·공간 유지. 지정 시 장소 전환.',
                }.get(line, line)
                lines.append(line)
            body = '\n'.join(lines)
        elif name == 'opening':
            data = json.loads(body)
            body = table(records(data.pop('objects')), ('id', 'label', 'kind', 'presence', 'screen', 'facingCamera'))
            if data:
                body += '\n' + encode(data)
        elif name == 'key_actions':
            data = json.loads(body)
            actions = ([item for group in data['groups'] for item in records(group)]
                       if isinstance(data, dict) and 'groups' in data else records(data))
            body = table(actions, ('object', 'time', 'action', 'target', 'channel', 'travel', 'tracking', 'completion'))
        elif name == 'camera':
            data = json.loads(body)
            shots = records(data['shots'] if isinstance(data, dict) else data)
            if isinstance(data, dict) and data.get('viewDefaults'):
                views = 'View defaults ' + encode(data['viewDefaults']) + '\n'
            else:
                views = ''
            lines = []
            for shot in shots:
                checkpoints = shot.pop('checkpoints', None)
                lines.append(encode(shot))
                if checkpoints:
                    if isinstance(checkpoints, dict) and checkpoints.get('defaults'):
                        lines.append('Shot defaults ' + encode(checkpoints['defaults']))
                        checkpoints = checkpoints['records']
                    lines.append(table(records(checkpoints), ('time', 'targets', 'views')))
            body = views + '\n'.join(lines)
        elif name == 'state_continuity':
            data = json.loads(body)
            changes = records(data.pop('changes', []))
            roots = records(data.pop('root', []))
            if data.get('rule') == 'Persist states, prop contact, staging and timed action order/overlap.':
                data.pop('rule')
            lines = ['상태·접촉·배치와 행동 순서·겹침 유지.']
            if changes:
                lines.append(table(changes, ('time', 'object', 'state', 'kind')))
            if roots:
                shared = {key: value for key, value in roots[0].items() if key != 'object'
                          and all(item.get(key) == value for item in roots)}
                if len(roots) > 1 and all(set(item) == {*shared, 'object'} for item in roots):
                    lines.append('Roots ' + encode([item['object'] for item in roots]) + ': ' + encode(shared))
                else:
                    lines.append(table(roots, ('object', 'time', 'state', 'anchor')))
            tasks = data.get('unresolvedCore')
            if isinstance(tasks, list) and tasks and all(isinstance(item, dict) for item in tasks):
                lines.append('확정 연출을 유지하며 미해결 항목만 보완.')
                lines.append(table(data.pop('unresolvedCore'), ('kind', 'subjects', 'target', 'time', 'value', 'detail')))
                rule = data.get('completionRule', '')
                if rule.startswith('Complete unresolvedCore and pending action/flow tasks.'):
                    data['completionRule'] = ('미구현 행동·전환 보완. 확정 시간·컷·카메라·배역·음성 유지. 누락 씬에만 원본 순서로 임시 시간 재배분. sourceCards는 0부터.')
            if data:
                lines.append(encode(data))
            body = '\n'.join(lines)
        elif name == 'scene_flow':
            data = json.loads(body)
            beats = data.get('beats')
            if isinstance(beats, dict) and beats.get('defaults') == {'mode': 'continue'}:
                data.pop('beats')
                if data.get('rule', '').startswith('Beats continue the same take'):
                    data.pop('rule')
                boundary = data.get('boundaryContinuity')
                if isinstance(boundary, dict) and set(boundary.get('defaults', {})) == {'objects'}:
                    times = records(boundary.get('records', []))
                    if times and all(set(item) == {'time'} for item in times):
                        data['boundaryContinuity'] = {'objects': boundary['defaults']['objects'],
                                                      'times': [item['time'] for item in times]}
                body = 'Continuing beats (same take):\n' + table(records(beats['records']), ('time', 'outcome'))
                if data:
                    body += '\n' + encode(data)
        if (name, body) not in (('cast_assets', '[]'), ('common_policies', '')):
            result.append({**row, 'text': header + '\n' + body})
    return result

def seedance_final_sections(sections):
    """Render verified cues and persistent appearance once for Seedance."""
    import json
    import re

    by_name = {row['name']: row['text'].split('\n', 1)[1] for row in sections}
    reference = by_name.get('references', '')
    alias_line = next((line.removeprefix('Visual IDs: ') for line in reference.splitlines()
                       if line.startswith('Visual IDs: ')), '{}')
    aliases = {value: key for key, value in json.loads(alias_line).items()}

    def encode(value):
        return json.dumps(value, ensure_ascii=False, separators=(',', ':'))

    def alias_ids(values):
        return [aliases.get(value, value) for value in values]

    cue_marker = 'ASSIGNED CUES\n'
    voice_header, cue_separator, cue_payload = by_name.get('voice_dialogue', '').partition(cue_marker)
    cues, cue_tail = [], ''
    utterance_numbers = {}
    if cue_separator and cue_payload.startswith('['):
        cues, end = json.JSONDecoder().raw_decode(cue_payload)
        cue_tail = cue_payload[end:].strip()
        utterance_numbers = {cue.get('utteranceId'): number for number, cue in enumerate(cues, 1)
                             if cue.get('utteranceId')}
    result = []
    for row in sections:
        name = row['name']
        header, body = row['text'].split('\n', 1)
        if name == 'references':
            short = {
                'Output ': lambda line: line.split(';')[0] + ', 시간 단위 초.',
                'Image ': lambda line: line.split(' is the opening composition only;')[0] +
                    '은 첫 구도·가시성·자세 고정용. 이후 장면 초기화 금지.',
                'Cast: ': lambda line: line.split(' total, including offscreen.')[0] + ' (화면 밖 포함).',
            }
            lines = []
            for line in body.splitlines():
                replacement = next((fn for prefix, fn in short.items() if line.startswith(prefix)), None)
                if replacement and (not line.startswith('Image ') or ' is the opening composition only;' in line):
                    line = replacement(line)
                if line.startswith('Visual IDs: '):
                    line = 'ID: ' + ', '.join(f'{key}={value}' for value, key in aliases.items())
                lines.append(line)
            metadata_rules = {
                '지시 라벨은 화면에 표시하지 않는다.': '라벨 표시 금지.',
                '개별 값이 기본값보다 우선.': '개별값 우선.',
                'viewDefaults는 측정 구도에 적용.': '',
                'pathChanges 시점의 카메라 방향 전환 유지.': 'pathChanges 방향 유지.',
                '행 값은 열 순서대로.': '',
            }
            body = '\n'.join(value for line in lines if (value := metadata_rules.get(line, line)))
        elif name == 'common_policies':
            lines = []
            fixed_prefixes = (
                '최신 허용 요청 우선.', '인물별 독립 반응.', '공간·소품·동작·카메라 연속성 유지.',
                '대역은 대응 에셋으로 완전히 교체.', '미지정 배경은 한국적 분위기.',
            )
            fixed_short = (
                '최신 지시·수량·시간·방향·스타일 유지. 자연스러운 관절·접지·접촉. 요청 외 인물·사건·자막 금지, 기존 표지 유지.',
                '독립 반응. 지정된 동시 동작·정지 유지, 임의 반복 금지.',
                '공간·소품·동작·카메라 연속, 지정 컷·시간 전환 적용.',
                '대역은 에셋으로 교체. 동일 얼굴·의상·헤어. 시트=인물별 여러 시점. 배경의 빛·장소·분위기에 맞춰 배치·원근 재구성.',
                '지정 장소·시대·스타일 우선, 미지정 시 한국적 배경.',
            )
            for line in body.splitlines():
                if line == ('Audio: generate only the requested voices, music, ambience and effects; honor explicit silence '
                            'and prohibitions. Generated audio does not imply background music. Keep the requested voices intelligible.'):
                    line = '요청한 음향만, 무음·금지 조건 준수. 명료한 대사, 미요청 BGM 금지.'
                else:
                    line = next((rule for prefix, rule in zip(fixed_prefixes, fixed_short)
                                 if line.startswith(prefix)), line)
                lines.append(line)
            body = '\n'.join(lines)
        elif name == 'user_context':
            prefix = 'NON-SPOKEN CONTEXT: source intent for listed unresolvedCore tasks only; preserve other confirmed direction.\n'
            if body.startswith(prefix):
                body = '미해결 보완 참고(발화 금지). 확정 연출 유지.\n' + body.removeprefix(prefix)
            body = body.replace('LATEST USER REQUEST\n아래 장면 순서대로 숏폼 프리비즈를 만들어 주세요.\n\n',
                                'LATEST USER REQUEST\n', 1)
        elif name == 'voice_dialogue' and cues:
            lines = []
            for line in voice_header.splitlines():
                if line.startswith(('Speak each assigned line as natural conversation, without sung or chanted delivery.',
                                    'SCENE FLOW/STATE CONTINUITY/USER CONTEXT and PERFORMANCE NOTES are non-spoken.',
                                    'Explicit speaker language wins;', 'Use cue start/end when provided;')):
                    continue
                if line.startswith('ORDINARY DIALOGUE: Perform like actors speaking'):
                    line = '배우의 실제 대화처럼 이어 말하고 호흡·감정·억양을 자연스럽게 표현. 낭독과 노래 금지.'
                lines.append(line)
            lines.append('ASSIGNED CUES · 순번: 시간, 화자, 언어, 모드, 원문')
            for number, cue in enumerate(cues, 1):
                consumed = {'text', 'speakers', 'language', 'mode', 'sourceScene', 'order', 'utteranceId'}
                if cue.get('delivery') == 'sequential':
                    consumed.add('delivery')
                if cue.get('speakers') == cue.get('voiceRefs'):
                    consumed.add('voiceRefs')
                elif 'voiceRefs' in cue:
                    cue = {**cue, 'voiceRefs': alias_ids(cue['voiceRefs'])}
                interval = cue.get('sceneInterval')
                if 'start' in cue and 'end' in cue:
                    interval = [cue['start'], cue['end']]
                    consumed.update(('start', 'end'))
                values = [interval, alias_ids(cue['speakers']), cue.get('language'), cue.get('mode'), cue['text']]
                extras = {key: value for key, value in cue.items() if key not in consumed | {'sceneInterval'}}
                if extras:
                    values.append(extras)
                lines.append(f'{number}: ' + encode(values))
            if cue_tail:
                lines.append(cue_tail.replace(
                    'Keep all characters silent during these intervals; preserve requested ambience and effects.\n', ''))
            body = '\n'.join(lines)
        elif name == 'performance_notes' and utterance_numbers:
            prefix, separator, payload = body.partition('\n[')
            if separator:
                notes = json.loads('[' + payload)
                if all(note.get('utteranceId') in utterance_numbers and
                       set(note) <= {'cue', 'speakers', 'utteranceId', 'deliveryContext'} for note in notes):
                    lines = ['연기 지시(읽지 않음). 번호는 대사 순번.']
                    for note in notes:
                        number = utterance_numbers[note['utteranceId']]
                        if note.get('speakers') != cues[number - 1].get('speakers'):
                            break
                        lines.append(f"{number}: {note['deliveryContext']}")
                    else:
                        body = '\n'.join(lines)
        elif name == 'cast_assets':
            cast = json.loads(body)
            projected = []
            for actor in cast:
                if 'id' not in actor:
                    projected.append(actor)
                    continue
                actor = dict(actor)
                actor['id'] = aliases.get(actor['id'], actor['id'])
                voice = actor.get('voice')
                appearance = actor.get('appearance')
                if isinstance(voice, dict):
                    voice = dict(voice)
                    if voice.get('delivery') == {'prosody': 'context-sensitive'}:
                        voice.pop('delivery')
                    age = voice.get('age')
                    if isinstance(appearance, dict) and isinstance(age, dict):
                        if age.get('declared') == [appearance.get('age')] and age.get('status') == 'explicit':
                            voice.pop('age')
                    actor['voice'] = voice
                actor.pop('defaultPersona', None)  # Acting is owned by scenario and performance notes.
                projected.append(actor)
            if all('id' in actor and set(actor) <= {'id', 'images', 'label', 'appearance', 'voice'}
                   for actor in projected):
                fields = ('id', 'images', 'label', 'appearance', 'voice')
                body = '/'.join(fields) + '\n' + '\n'.join(
                    encode([actor.get(field) for field in fields]) for actor in projected)
            else:
                body = '\n'.join(encode(actor) for actor in projected)
        elif name == 'opening':
            lines = body.splitlines()
            for index, line in enumerate(lines[1:], 1):
                if not line.startswith('['):
                    continue
                item = json.loads(line)
                if len(item) == 7 and item[6] == {'ownership': [], 'posture': None}:
                    item.pop()
                    lines[index] = encode(item)
            if any(a != b for a, b in zip(lines, body.splitlines())):
                lines[0] += ' (미표기 소지 없음; 자세 미지정)'
            body = '\n'.join(lines)
        elif name == 'camera':
            body = body.replace('"rule":"Connect camera checkpoints smoothly; no resets or timing changes."',
                                '"rule":"구도 사이 부드럽게 연결, 리셋·시간 변경 금지"')
            body = body.replace('"measuredMotion":"continuous transition then stationary"',
                                '"motion":"연속 이동 후 정지"')
            body = body.replace('"convention":"viewed from above the subjects"',
                                '"viewedFrom":"위"')
        elif name == 'scene_flow':
            lines = body.splitlines()
            if lines[-1].startswith('{'):
                data = json.loads(lines[-1])
                boundary = data.get('boundaryContinuity')
                if isinstance(boundary, dict) and set(boundary) == {'defaults', 'records'}:
                    records = boundary['records']
                    if isinstance(records, list) and all(set(item) == {'time'} for item in records):
                        defaults = boundary['defaults']
                        if set(defaults) <= {'objects', 'appearanceStates'}:
                            body = ('\n'.join(lines[:-1]) + '\n경계 ' +
                                    encode([item['time'] for item in records]) +
                                    ': ' + encode(defaults.get('objects', [])) + '의 상태 유지.')
        elif name == 'appearance_timeline':
            data = json.loads(body)
            # An unchanged timeline already represented by cast assets needs no second copy.
            states = data.get('states')
            if isinstance(states, dict) and states.get('columns') and states.get('rows'):
                states = [dict(zip(states['columns'], item)) for item in states['rows']]
            cast = {aliases.get(actor['id'], actor['id']): actor.get('appearance', {})
                    for actor in json.loads(by_name.get('cast_assets', '[]')) if 'id' in actor}
            if (not data.get('changes') and isinstance(states, list) and states
                    and len({state.get('object') for state in states}) == len(states)
                    and all(state.get('appearanceAuthority') == 'registered_asset'
                            and state.get('descriptionFromCast') == state.get('object')
                            and isinstance(cast.get(state['object']), dict)
                            and all(cast[state['object']].get(k) == v
                                    for k, v in (state.get('appearance') or {}).items())
                            and set(state) <= {'id', 'object', 'appearance', 'appearanceAuthority', 'descriptionFromCast'}
                            for state in states)):
                body = ''
        elif name in ('key_actions', 'state_continuity') and cues:
            # Structured cue text owns speech. Keep any unmatched speech intent in place.
            speech_by_actor = {(aliases.get(actor, actor), cue['text'])
                               for cue in cues for actor in cue['speakers']}
            if name == 'key_actions':
                lines = body.splitlines()
                for index, line in enumerate(lines[1:], 1):
                    action = json.loads(line)
                    if len(action) == 8 and action[2] == 'speak' and isinstance(action[7], dict):
                        note = action[7]
                        match = re.fullmatch(r'[^:\n]+:\s*"(.*)"', note.get('intent', ''))
                        if match and (action[0], match[1]) in speech_by_actor and set(note) <= {'intent', 'previs'}:
                            while action and action[-1] is None:
                                action.pop()
                            # Leave the movement/timing record; remove redundant source speech intent.
                            if len(action) == 8:
                                action.pop()
                            lines[index] = encode(action)
                body = '\n'.join(lines)
            else:
                lines = body.splitlines()
                for index, line in enumerate(lines):
                    if line.startswith('['):
                        values = json.loads(line)
                        if len(values) == 4 and values[3] == 'state_change':
                            lines[index] = encode(values[:3])
                if lines[-1].startswith('{'):
                    state = json.loads(lines[-1])
                    unresolved = state.get('unresolvedCore')
                    if isinstance(unresolved, dict) and set(unresolved) == {'defaults', 'records'}:
                        defaults = unresolved['defaults']
                        if isinstance(unresolved['records'], list):
                            unresolved = [{**defaults, **task} for task in unresolved['records']]
                    if isinstance(unresolved, list):
                        pending = []
                        for task in unresolved:
                            detail = task.get('detail')
                            match = re.fullmatch(r'[^:\n]+:\s*"(.*)"', detail) if isinstance(detail, str) else None
                            actor = task.get('subjects', [])
                            if (task.get('kind') == 'action' and task.get('value') == 'speak' and match
                                    and len(actor) == 1 and (actor[0], match[1]) in speech_by_actor
                                    and set(task) <= {'kind', 'value', 'subjects', 'detail', 'implementation', 'completionTarget'}):
                                continue
                            if (task.get('kind') == 'vocal_duration_mismatch'
                                    and task.get('timingPolicy') == 'existing_proportional_scaling'
                                    and task.get('action') == 'retain_selected_duration_and_exact_words'):
                                continue
                            pending.append(task)
                        if pending:
                            state['unresolvedCore'] = pending
                        else:
                            state.pop('unresolvedCore', None)
                            if str(state.get('completionRule','')).startswith('Complete unresolvedCore and pending action/flow tasks.'):
                                state['completionRule'] = '확정 카메라·시간·배역·대사를 유지하고 명시된 미구현 항목만 보완.'
                        lines[-1] = encode(state) if state else ''
                        body = '\n'.join(line for line in lines if line).replace('\ntime/object/state/kind/extras\n', '\n시간/객체/상태/유형/추가\n', 1)
        if body:
            result.append({**row, 'text': header + '\n' + body})
    return result
