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


def compact_delivery_sections(sections):
    """Project verified source sections into the smaller provider payload."""
    import json
    from collections import Counter
    from .policy import compact_delivery_policy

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
            row['text'] = header + '\n' + compact_delivery_policy(name, body)

    def project(value):
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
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
                    # Vocal-mode diagnostics describe uncertainty in the proxy.
                    # Confirmed cues and original user context own final delivery.
                    def keep_task(row):
                        return row.get('kind') != 'vocal_mode_sequence_unresolved'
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
    return compact
