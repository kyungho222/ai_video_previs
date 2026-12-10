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


def _project_mp4_observations(values, samples, *, deduplicate=False, media_roles=False, strict_evidence=False):
    """Delegate only measured visual detail to the matching, full-length video."""
    def expand(value):
        if isinstance(value, list):
            return value
        return [{**value['defaults'], **row} for row in value['records']]

    opening = values.get('opening', {})
    opening_objects = expand(opening.get('objects', []))
    for row in opening_objects:
        if row.get('evidence') == 'measured' and row.get('presence') == 'in_frame':
            for key in ('screen', 'facingCamera'):
                row.pop(key, None)
    if opening_objects:
        opening['objects'] = opening_objects

    measured_camera = {'views', 'measuredPath', 'travel', 'pace', 'pathChanges', 'viewpointSweep', 'settlesAfter'}

    def project_shots(shots):
        rows = expand(shots)
        for shot in rows:
            if 'checkpoints' in shot:
                shot['checkpoints'] = project_shots(shot['checkpoints'])
            if shot.get('measuredMotion'):
                for key in measured_camera:
                    shot.pop(key, None)
                if shot.get('movement') != 'locked' or shot['measuredMotion'] == 'stationary in measured samples':
                    shot.pop('measuredMotion')
        return rows

    shots = []
    if 'camera' in values:
        camera = values['camera']
        if isinstance(camera, dict) and 'shots' in camera:
            camera['shots'] = project_shots(camera['shots'])
            shots = camera['shots']
        else:
            values['camera'] = project_shots(camera)
            shots = values['camera']

    visible = {}
    previous = set()
    for sample in sorted(samples, key=lambda row: row['time']):
        current = {obj['id'] for obj in sample.get('subjects', [])
                   if obj.get('projectionPresence') == 'in_frame'}
        visible[round(sample['time'], 6)] = previous & current
        previous = current
    state = values.get('state_continuity', {})
    if 'changes' in state and not strict_evidence:
        travel = {'travel_start', 'travel_stop', 'travel_direction_change'}
        state['changes'] = [row for row in expand(state['changes']) if not (
            row.get('kind') in travel
            and set(row) <= {'kind', 'time', 'object', 'direction'}
            and row.get('object') in visible.get(row.get('time'), ())
        )]
    if media_roles and 'unresolvedCore' in state:
        # An unresolved framing requirement is still unresolved. Its existing
        # camera event can carry that status if the subject and scope match.
        checkpoints = [checkpoint for shot in shots for checkpoint in shot.get('checkpoints', [shot])]
        pending = []
        for task in expand(state['unresolvedCore']):
            matches = []
            if (task.get('kind') == 'camera' and task.get('subjects')
                    and task.get('implementation') in ('unknown', 'unverified')
                    and task.get('completionTarget', 'final_video_model') == 'final_video_model'
                    and set(task) <= {'kind', 'value', 'subjects', 'time', 'implementation', 'completionTarget'}):
                matches = [shot for shot in checkpoints
                           if shot.get('framing') == task.get('value')
                           and set(shot.get('targets', ())) == set(task['subjects'])
                           and ('time' not in task or shot.get('time') == task['time'])]
            if len(matches) == 1:
                matches[0]['구도확인'] = True
            else:
                pending.append(task)
        if pending:
            state['unresolvedCore'] = pending
        else:
            state.pop('unresolvedCore')
    if not deduplicate:
        return {}
    flow = values.get('scene_flow', {})
    beats = expand(flow.get('beats', []))
    outcomes = {tuple(beat['time']): beat['outcome'] for beat in beats
                if beat.get('time') and isinstance(beat.get('outcome'), str) and not beat.get('completion')}
    actions = values.get('key_actions', [])
    groups = actions['groups'] if isinstance(actions, dict) and 'groups' in actions else [actions]
    owned_outcomes = set()
    for group in groups:
        # Keep the action, timing and unconfirmed status. The identical prose
        # is already carried by the enclosing timed beat.
        rows = expand(group)
        for action in rows:
            if (media_roles and not strict_evidence and action.get('evidence') == 'sampled'
                    and action.get('channel') == 'movement' and action.get('travel')
                    and action['travel'] != 'stationary'
                    and action.get('action') not in ('stop', 'fall', 'jump')
                    and not action.get('completion') and not action.get('target')):
                lo, hi = action['time']
                span = [sample for sample in samples if lo <= sample['time'] <= hi]
                if len(span) > 1 and span[0]['time'] == lo and span[-1]['time'] == hi and all(
                        any(obj['id'] == action['object'] and obj.get('projectionPresence') == 'in_frame'
                            for obj in sample.get('subjects', ())) for sample in span):
                    action.pop('travel')
            completion = action.get('completion')
            if not isinstance(completion, dict):
                continue
            if strict_evidence:
                # A beat outcome does not prove this actor, target or completion status.
                continue
            text = completion.get('intent')
            window = action.get('time')
            if (media_roles and isinstance(text, str) and window
                    and outcomes.get(tuple(window)) == text
                    and any(beat.get('time') == window and beat.get('mode') == 'continue'
                            and not (set(beat) - {'time', 'mode', 'outcome', 'conditions'})
                            and not beat.get('conditions') for beat in beats)):
                owned_outcomes.add((tuple(window), text))
                continue
            if isinstance(text, str) and window and any(
                a <= window[0] <= window[1] <= b and (outcome == text or outcome.startswith(text + ' '))
                for (a, b), outcome in outcomes.items()
            ):
                action['completion'] = {key: value for key, value in completion.items() if key != 'intent'}
        if isinstance(group, dict):
            # Materialize defaults so a removed per-action intent cannot be inherited.
            group.update(defaults={}, records=rows)
    if owned_outcomes:
        remaining = [beat for beat in beats if not (
            beat.get('mode') == 'continue' and not beat.get('conditions')
            and set(beat) <= {'time', 'mode', 'outcome', 'conditions'}
            and (tuple(beat.get('time', ())), beat.get('outcome')) in owned_outcomes)]
        flow['beats'] = remaining
    return outcomes


def _deduplicate_timed_context(body, outcomes, *, duration=None, windows=(), styles=None):
    import re

    from ..scene_intent import _source_time_range

    cards = re.split(r'(?m)(?=^##[ \t]+(?:씬|장면|연속 행동 구간|scene|shot)[ \t]*\d+\b)', body)
    for index, card in enumerate(cards[1:], start=1):
        scene, heading, footer = card.partition('\n## ')
        times = re.findall(r'(?mi)^-[ \t]*시간[ \t]*:[ \t]*(.+)$', scene)
        window = _source_time_range(times[0]) if len(times) == 1 else None
        outcome = outcomes.get(tuple(window)) if window else None
        if outcome:
            scene = re.sub(r'(?m)^-[ \t]*행동[ \t]*:[ \t]*' + re.escape(outcome) + r'[ \t]*\r?\n',
                           '', scene, count=1)
        if window and tuple(window) in windows and duration is not None:
            title, _, contents = scene.partition('\n')
            title_window = _source_time_range(title)
            if title_window in (None, window):
                if title_window is None:
                    title += f' ({window[0]:g}–{window[1]:g}초)'
                contents = re.sub(r'(?mi)^-[ \t]*시간[ \t]*:[ \t]*' + re.escape(times[0]) +
                                  r'[ \t]*(?:\r?\n|$)', '', contents, count=1)
                scene = title + '\n' + contents
        cards[index] = scene + heading + footer
    context = ''.join(cards)
    if duration is not None:
        context = re.sub(r'(?m)^-[ \t]*영상 길이[ \t]*:[ \t]*' + re.escape(f'{duration:g}') +
                         r'[ \t]*초[ \t]*\.?[ \t]*(?:\r?\n|$)', '', context)
    if styles:
        blocks = re.split(r'(?m)(?=^##[ \t]+)', context)
        for idx, block in enumerate(blocks):
            if re.match(r'^##[ \t]+캐릭터(?: 및 보이스)?[ \t]*\r?\n', block):
                def replace(match):
                    prefix, label, description = match.groups()
                    attributes = styles.get(label.strip(), ())
                    clauses = re.split(r'[,，][ \t]*', description)
                    kept = [clause for clause in clauses if not any(
                        clause.strip().rstrip('.。') in (value, value + ' 착용') for value in attributes)]
                    if kept == clauses:
                        return match[0]
                    return prefix + label + ': ' + ', '.join(kept) if kept else ''
                blocks[idx] = re.sub(r'(?m)^([ \t]*(?:[-*][ \t]+)?)([^:\n]+):[ \t]+([^\r\n]+)', replace, block)
        context = ''.join(blocks)
    return context


def compact_delivery_sections(sections, *, profile="", revision=2, mp4_samples=()):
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
            policy = compact_delivery_policy(name, body, concise=revision >= 5)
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
                    item = ('Complete unresolvedCore and pending action/flow tasks. Keep confirmed timing, cuts, '
                            'actions, camera, cast and voices. For missing scenes only, redistribute provisional '
                            'time in source order; keep explicit times. sourceCards start at 0.'
                            if revision >= 5 else
                            'Complete unresolvedCore and pending action/flow tasks. Keep confirmed windows, cuts, '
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
                if revision >= 5 and profile != 'seedance-v2' and key == 'propRule' and item == (
                    'Hands in heldProps stay occupied for their intervals; gestures never remove, '
                    'merge or release a prop. Only listed transfers/releases change ownership.'
                ):
                    item = ('Keep heldProps in their assigned hands. Gestures preserve each prop. '
                            'Only listed transfers/releases change owners.')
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

    media_roles = profile == 'seedance-v2' and bool(mp4_samples) and revision >= 4
    if mp4_samples:
        outcomes = _project_mp4_observations(values, mp4_samples, deduplicate=revision >= 3,
                                             media_roles=media_roles, strict_evidence=revision >= 5)
        duration = None
        camera = values.get('camera', [])
        shots = camera.get('shots', []) if isinstance(camera, dict) else camera
        windows = {tuple(checkpoint['time']) for shot in shots for checkpoint in shot.get('checkpoints', [shot])
                   if checkpoint.get('time')} if media_roles else set()
        # Rendered timestamps can end one frame short: use the declared output.
        if media_roles:
            import re
            refs = next((row['text'] for row in compact if row['name'] == 'references'), '')
            output = re.search(r'(?m)^Output (\d+(?:\.\d+)?)s;', refs)
            duration = float(output[1]) if output else None
        styles = {}
        timeline = values.get('appearance_timeline', {})
        scenes = timeline.get('scenes', [])
        objects = values.get('opening', {}).get('objects', [])
        if isinstance(objects, dict):
            objects = [{**objects['defaults'], **item} for item in objects['records']]
        labels = Counter(item.get('label') for item in objects)
        labels_by_id = {item['id']: item.get('label') for item in objects if labels[item.get('label')] == 1}
        if duration is not None and len(scenes) == 1 and scenes[0].get('time') == [0, duration]:
            assignments = {(item['object'], item['state']) for item in scenes[0].get('objects', [])}
            for state in timeline.get('states', []):
                label = labels_by_id.get(state['object'])
                if label and (state['object'], state['id']) in assignments:
                    styles[label] = tuple(value for key, value in state.get('appearance', {}).items()
                                          if key in ('hair', 'clothing') and isinstance(value, str))
        for row in compact:
            if row['name'] == 'user_context':
                row['text'] = _deduplicate_timed_context(row['text'], outcomes if revision < 5 else {},
                                                        duration=duration, windows=windows,
                                                        styles=styles if revision < 5 else None)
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

    replicate_mp4 = media_roles and revision >= 6
    uses_tables = False
    for row in compact:
        name = row['name']
        if name in projected:
            value = rewrite(projected[name], aliases)
            # Keep the opening object list in readable records.
            packed = pack(value) if name != 'opening' else value
            uses_tables |= packed != value
            row['text'] = row['text'].split('\n', 1)[0] + '\n' + encode(packed)
        elif replicate_mp4 and name == 'previs_corrections':
            _, _, body = row['text'].partition('\n')
            corrections = rewrite(json.loads(body), aliases)
            fields = ('time', 'subjects', 'target', 'instruction')
            if all(set(item) <= set(fields) for item in corrections):
                instruction_names = {'realize the requested grip and prop contact.': '지정 파지·소품 접촉 구현'}
                for item in corrections:
                    if isinstance(item.get('instruction'), str):
                        item['instruction'] = instruction_names.get(item['instruction'], item['instruction'])
                row['text'] = ('PREVIS CORRECTIONS\n해당 시간·대상만 보완(발화·표시 금지). 초/주체/대상/지시\n'
                    + '\n'.join(encode([item.get(key) for key in fields]) for item in corrections))
        elif name == 'references':
            if aliases:
                row['text'] += '\nObject aliases in visual sections: ' + encode({v:k for k,v in aliases.items()})
            if not mp4_samples:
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
                    line = line.split(';', 1)[0] + '; times in seconds.' + (
                        ' Sheets show asset views.' if revision < 5 or 'Sheet panels' in line else '')
                if line.startswith('Cast: ') and line.endswith('never add actors to resolve them.'):
                    line = line.split(', including hidden/offscreen ones.', 1)[0] + ' total, including offscreen.'
                if shortened := short_refs.get(line, line):
                    lines.append(shortened)
            row['text'] = '\n'.join(lines)
    if uses_tables:
        next(row for row in compact if row['name'] == 'references')['text'] += (
            '\nIn columns/rows tables, each row value matches its column in order.')

    if profile in ('seedance', 'seedance-v2'):
        compact = seedance_sections(compact, use_events=profile == 'seedance-v2' and revision >= 2,
                                    full_mp4=bool(mp4_samples) and revision >= 3, media_roles=media_roles,
                                    strict_evidence=revision >= 5, replicate_mp4=replicate_mp4)
    if profile == 'seedance-v2':
        compact = seedance_final_sections(compact, revision=revision, full_mp4=bool(mp4_samples) and revision >= 3)
    return compact


def seedance_sections(sections, *, use_events=False, full_mp4=False, media_roles=False,
                      strict_evidence=False, replicate_mp4=False):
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

    def table(items, fields, header=None):
        lines = []
        for row in items:
            values = [row.get(key) for key in fields]
            extras = {key: value for key, value in row.items() if key not in fields}
            if extras:
                values.append(extras)
            while values and values[-1] is None:
                values.pop()
            lines.append(encode(values))
        return (header or '/'.join(fields) + '/extras') + '\n' + '\n'.join(lines)

    def compact_rows(items, fields, header):
        """Use delimited scalars and JSON for nested or free-form values."""
        import re

        def cell(value):
            if isinstance(value, str) and re.fullmatch(r'[@\w -]+', value):
                return value
            if isinstance(value, list) and len(value) == 2 and all(type(n) in (int, float) for n in value):
                return '~'.join(map(encode, value))
            return encode(value) if value is not None else '-'

        lines = [header]
        for item in items:
            values = [item.get(key) for key in fields]
            extra = {key: value for key, value in item.items() if key not in fields}
            if extra:
                values.append(extra)
            while values and values[-1] is None:
                values.pop()
            lines.append('|'.join(map(cell, values)))
        return '\n'.join(lines)

    def camera_events(data):
        shots = records(data.get('shots', data) if isinstance(data, dict) else data)
        view_defaults = data.get('viewDefaults', {}) if isinstance(data, dict) else {}
        segments, spans = [], []
        for shot in shots:
            shot = dict(shot)
            children = shot.pop('checkpoints', None)
            if children:
                spans.append(shot)
            for item in records(children) if children else [shot]:
                item = dict(item)
                if 'views' in item:
                    item['views'] = [{**view_defaults, **view} for view in records(item['views'])]
                # Only identical locked segments may lose an intermediate boundary.
                if segments and item.get('transition', 'continuous') == 'continuous':
                    previous = segments[-1]
                    view0 = [{k: v for k, v in view.items() if k != 'time'}
                             for view in previous.get('views', [])]
                    view1 = [{k: v for k, v in view.items() if k != 'time'}
                             for view in item.get('views', [])]
                    stable_fields = {'time', 'targets', 'framing', 'movement', 'transition', 'views', 'measuredMotion'}
                    if (item.get('movement') == previous.get('movement') == 'locked'
                            and item.get('measuredMotion') in (None, 'stationary in measured samples')
                            and set(item) <= stable_fields and set(previous) <= stable_fields
                            and item['time'][0] == previous['time'][1] and view0 == view1 and len(view1) <= 1
                            and all(previous.get(key) == item.get(key) for key in
                                    ('targets', 'framing', 'measuredMotion'))
                            and not any(span['time'][0] == item['time'][0] for span in spans)):
                        previous['time'] = [previous['time'][0], item['time'][1]]
                        continue
                segments.append(item)
        defaults = {}
        fields = ('targets', 'framing', 'movement', 'transition')
        for field in fields:
            if segments and field in segments[0] and all(item.get(field) == segments[0][field] for item in segments):
                defaults[field] = segments[0][field]
        views = [view for item in segments for view in item.get('views', [])]
        for field in ('view', 'elevation'):
            if views and field in views[0] and all(view.get(field) == views[0][field] for view in views):
                defaults[field] = views[0][field]
        sweeps = [item.get('viewpointSweep') for item in segments if item.get('viewpointSweep')]
        shared_sweep = sweeps[0] if len(sweeps) > 1 and all(sweep == sweeps[0] for sweep in sweeps) else None
        if shared_sweep:
            defaults['표시 구간 회전'] = shared_sweep
        lines = ['초/카메라. 생략값 상속.' if full_mp4 else '초 구간/카메라. 대상·구도·이동 방식·전환만 상속.']
        if defaults:
            lines.append('기본 ' + encode(defaults))
        for span in spans:
            # The span is an authored keep-running instruction, not a cut.
            lines.append('연속 테이크 ' + encode(span['time']) + (' ' + encode(
                {k: v for k, v in span.items() if k not in ('time', 'continuousTake', 'rule')})
                if set(span) - {'time', 'continuousTake', 'rule'} else ''))
            if span.get('rule') not in (None, 'Connect camera checkpoints smoothly; no resets or timing changes.'):
                lines.append(span['rule'])
        view_fields = ('time', 'view', 'elevation')
        previous = {key: defaults[key] for key in fields if key in defaults}
        motion_terms = {'stationary in measured samples': '정지', 'moving': '이동',
                        'continuous transition then stationary': '이동 후 정지'}
        for item in segments:
            changes = {key: value for key, value in item.items() if key not in (*fields, 'time', 'views')}
            if 'measuredMotion' in changes:
                measured = changes.pop('measuredMotion')
                changes['관측'] = motion_terms.get(measured, measured)
            if shared_sweep and changes.get('viewpointSweep') == shared_sweep:
                changes.pop('viewpointSweep')
                changes['회전'] = True
            if has_video:
                # The actual reference owns intermediate path samples, while
                # explicit segments, cuts, motion direction and bend times remain.
                changes.pop('measuredPath', None)
                changes.pop('pace', None)
            for field in fields:
                if field in item and item[field] != previous.get(field):
                    changes[field] = item[field]
                if field in item:
                    previous[field] = item[field]
            if item.get('transition') == 'cut':
                changes['transition'] = 'cut'
            view_changes = []
            for view in item.get('views', []):
                values = [view.get(field) if field not in defaults else None for field in view_fields]
                extra = {k: v for k, v in view.items() if k not in view_fields}
                if extra:
                    values.append(extra)
                while len(values) > 1 and values[-1] is None:
                    values.pop()
                if len(values) > 1:
                    view_changes.append(values)
            if view_changes:
                changes['views'] = view_changes
            lines.append(encode([item['time'], changes] if changes else [item['time']]))
        if any('views' in item for item in segments) and any(
                k not in defaults for v in views for k in v if k != 'time'):
            lines.append('views=초/방향/높이/추가')
        if spans and not full_mp4:
            lines.append('연속 테이크 내 부드럽게 연결, 리셋 금지.')
        return '\n'.join(lines)

    def state_events(changes, opening, has_video):
        previous = {obj['id']: {k: v for k, v in obj.items()
                    if k in ('posture', 'presence', 'ownership', 'contact', 'rendered')}
                    for obj in opening}
        events = []
        reset_times = iter(space_changes)
        reset_at = next(reset_times, None)
        for row in changes:
            while reset_at is not None and reset_at <= row['time']:
                previous.clear()
                reset_at = next(reset_times, None)
            if (row.get('kind') != 'state_change' or set(row) - {'kind', 'time', 'object', 'objects', 'state'}
                    or not isinstance(row.get('state'), dict)):
                events.append(row)
                continue
            grouped = []
            for actor in row.get('objects') or [row.get('object')]:
                prior = previous.setdefault(actor, {})
                previous_presence = prior.get('presence')
                delta = {k: v for k, v in row['state'].items()
                         if not (not strict_evidence and k == 'presence' and (v == 'unknown' or
                                 (has_video and (not media_roles or
                                  (v == 'in_frame' and previous_presence not in ('hidden', 'offscreen'))))))
                         and (k not in prior or prior[k] != v)}
                prior.update(delta)
                if delta:
                    match = next((item for item in grouped if item[1] == delta), None)
                    if match:
                        match[0].append(actor)
                    else:
                        grouped.append(([actor], delta))
            for actors, delta in grouped:
                event = {'time': row['time'], 'state': delta}
                event['object'] = actors[0] if len(actors) == 1 else actors
                events.append(event)
        return events

    bodies = {row['name']: row['text'].split('\n', 1)[1] for row in sections}
    opening = records(json.loads(bodies['opening'])['objects']) if 'opening' in bodies else []
    space_changes = []
    if strict_evidence and 'scene_flow' in bodies:
        flow = json.loads(bodies['scene_flow'])
        space_changes = sorted(beat['time'][0] for beat in records(flow.get('beats', []))
                               if beat.get('time') and beat.get('mode') in ('time_jump', 'location_change'))
    actions = []
    if use_events and 'key_actions' in bodies:
        data = json.loads(bodies['key_actions'])
        actions = ([item for group in data['groups'] for item in records(group)]
                   if isinstance(data, dict) and 'groups' in data else records(data))
    movement_conflicts = set()
    def stationary_mismatch(task):
        return (task.get('kind') == 'action_intent_execution_conflict'
                and task.get('execution') == 'stationary between measured endpoints'
                and task.get('completionTarget', 'final_video_model') == 'final_video_model'
                and set(task) <= {'kind', 'object', 'time', 'intent', 'execution', 'implementation', 'completionTarget'}
                and all(task.get(key) is not None for key in ('object', 'time', 'intent')))

    if replicate_mp4 and 'state_continuity' in bodies:
        pending = records(json.loads(bodies['state_continuity']).get('unresolvedCore', []))
        movement_conflicts = {(row['object'], tuple(row['time']), row['intent'])
                              for row in pending if stationary_mismatch(row)}
        movement_conflicts &= {(action['object'], tuple(action['time']), action['action'])
                               for action in actions if action.get('travel') == 'stationary'}
    has_video = use_events and any(line.startswith(('Video 1 is the confirmed executed',
        'Use the reference video for camera framing')) for line in bodies.get('references', '').splitlines())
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
                if use_events and line.startswith('Video 1 is the confirmed executed staging,'):
                    line = 'Video 1의 동선·자세·동작 순서·카메라 유지, 외형·세부 연기 개선. 재연출 금지.'
                if use_events and line == 'pathChanges 시점의 카메라 방향 전환 유지.':
                    continue  # The entry in CAMERA explicitly gives the bend and time.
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
            fields = ('object', 'time', 'action', 'target', 'channel', 'travel', 'tracking', 'completion')
            if replicate_mp4:
                fields = ('object', 'time', 'action', 'target', 'channel')
                for item in actions:
                    if item.get('travel') != 'stationary':
                        continue
                    if (item['object'], tuple(item['time']), item['action']) in movement_conflicts:
                        item['travel'] = 'MP4 제자리, 요청 동선 보완'
                    elif item.get('channel') in ('gaze', 'expression'):
                        item.pop('travel')  # Sampled root displacement is not a gaze/expression instruction.
                    else:
                        item['travel'] = '정지'
                fields += ('travel', 'hand', 'ownership', 'releaseTarget')
                body = compact_rows(actions, fields, '주체|초|행동|대상|채널|이동|손|소유권|놓을곳|추가')
            else:
                body = table(actions, fields)
        elif name == 'camera':
            data = json.loads(body)
            if use_events:
                result.append({**row, 'text': header + '\n' + camera_events(data)})
                continue
            shots = records(data.get('shots', data) if isinstance(data, dict) else data)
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
            if replicate_mp4:
                manipulated = {item.get('target') for item in actions if item.get('ownership') == 'release'
                               and item.get('releaseTarget')}
                # Prop travel samples during an authored handling sequence are
                # redundant with the handling, release and support instructions.
                changes = [item for item in changes if not (
                    item.get('object') in manipulated
                    and item.get('kind') in ('travel_start', 'travel_stop', 'travel_direction_change')
                    and set(item) <= {'object', 'time', 'kind', 'direction'}
                    and any(action.get('target') == item['object'] and action.get('action') in ('hold', 'reach')
                            and action['time'][0] <= item['time'] <= action['time'][1] for action in actions))]
                corrected_roots = []
                for root in roots:
                    windows = [root['time']]
                    if root.get('state') == 'stationary' and root.get('anchor') == 'world (camera-independent)':
                        for actor, (start, end), _ in sorted(movement_conflicts):
                            if actor == root['object']:
                                windows = [[left, right] for lo, hi in windows
                                           for left, right in ((lo, min(hi, start)), (max(lo, end), hi))
                                           if left < right]
                    corrected_roots.extend({**root, 'time': interval} for interval in windows)
                roots = corrected_roots
            if data.get('rule') == 'Persist states, prop contact, staging and timed action order/overlap.':
                data.pop('rule')
            lines = ['상태·접촉·배치와 행동 순서·겹침 유지.']
            if use_events:
                # Posture already established by a same-time explicit action is
                # owned by KEY ACTIONS. A different measured posture stays visible.
                for event in changes:
                    state = event.get('state') or {}
                    if not strict_evidence and 'posture' in state and any(action.get('object') == event.get('object')
                            and action.get('channel') == 'posture' and action['time'][0] == event['time']
                            and action.get('action') == state['posture'] for action in actions):
                        state.pop('posture')
                changes = state_events(changes, opening, has_video)
                lines = ['초기 상태 유지, 표본 가시성은 관측값.']
                if data.get('propRule') == ('Hands in heldProps stay occupied for their intervals; gestures never remove, '
                        'merge or release a prop. Only listed transfers/releases change ownership.'):
                    data['propRule'] = '소지 손 유지. 지정 전달·놓기만 소유권 변경.'
                if strict_evidence and data.get('heldProps'):
                    holds = records(data['heldProps'])
                    fields = ('prop', 'owner', 'hand', 'time')
                    if all(set(hold) == set(fields) for hold in holds):
                        lines.append('소지(소품/소유자/손/시간): ' +
                                     encode([[hold[key] for key in fields] for hold in holds]))
                        data.pop('heldProps')
                if supports := data.get('supports'):
                    rows = records(supports)
                    if all(set(item) == {'object', 'support', 'kind'} and item['kind'] == 'supported_by'
                           for item in rows):
                        lines.append('지지(객체/지지물): ' + encode([[item['object'], item['support']] for item in rows]))
                        data.pop('supports')
                if has_video and data.get('rule') == ('States persist until an explicit change. Preserve simultaneous channels, '
                        'action order, prop ownership and contact/release; source video governs continuous paths and actual visibility.'):
                    data.pop('rule')
                    lines.append('동시 동작·순서·접촉·소지 유지. 동선·가시성은 Video 1 기준.')
                staging = data.get('relativeStaging')
                if has_video and not strict_evidence and staging and all(
                        item.get('reference') == 'evaluated camera projection'
                        and set(item) <= {'time', 'left', 'right', 'reference'}
                        for item in records(staging)):
                    data.pop('relativeStaging')
                    lines.append('화면 좌우는 Video 1 기준.')
            if changes:
                fields = ('time', 'object', 'state', 'kind')
                if use_events:
                    presence = {}
                    state_changes = []
                    for event in changes:
                        if (set(event) == {'time', 'object', 'state'}
                                and set(event['state']) == {'presence'}
                                and event['state']['presence'] in ('in_frame', 'offscreen')):
                            presence.setdefault(event['state']['presence'], []).append([event['time'], event['object']])
                        else:
                            state_changes.append(event)
                    for value, rows in presence.items():
                        label = '화면 안' if value == 'in_frame' else '화면 밖'
                        lines.append(label + '(초/객체): ' + encode(rows))
                    changes = state_changes
                if changes:
                    if replicate_mp4:
                        lines.append(compact_rows(changes, ('time', 'object', 'state', 'kind', 'direction'),
                                                  '초|객체|상태|변화|방향|추가'))
                    else:
                        lines.append(table(changes, fields))
            if roots:
                shared = {key: value for key, value in roots[0].items() if key != 'object'
                          and all(item.get(key) == value for item in roots)}
                if len(roots) > 1 and all(set(item) == {*shared, 'object'} for item in roots):
                    if (use_events and set(shared) == {'anchor', 'state', 'time'}
                            and shared['anchor'] == 'world (camera-independent)' and shared['state'] == 'stationary'):
                        lines.append('월드 위치 고정: ' + encode([item['object'] for item in roots]) + ' ' + encode(shared['time']))
                    else:
                        lines.append('Roots ' + encode([item['object'] for item in roots]) + ': ' + encode(shared))
                elif strict_evidence and all(
                    set(item) == {'object','time','state','anchor'}
                    and item['state'] == 'stationary' and item['anchor'] == 'world (camera-independent)'
                    for item in roots
                ):
                    lines.append('월드 위치 고정(객체/시간): ' + encode([[item['object'],item['time']] for item in roots]))
                else:
                    lines.append(table(roots, ('object', 'time', 'state', 'anchor')))
            tasks = data.get('unresolvedCore')
            if use_events and tasks:
                tasks = records(tasks)
                lines.append('미해결 보완(확정 연출 유지).' if replicate_mp4 else '미해결 항목 보완(확정 연출 유지).')
                compact_tasks = []
                for task in tasks:
                    if (task.get('kind') == 'vocal_duration_mismatch'
                            and task.get('timingPolicy') == 'existing_proportional_scaling'
                            and task.get('action') == 'retain_selected_duration_and_exact_words'):
                        continue  # VOICE DIALOGUE carries the scaled timing and exact words.
                    detail = task.get('detail')
                    if replicate_mp4:
                        if (stationary_mismatch(task)
                                and (task['object'], tuple(task['time']), task['intent']) in movement_conflicts):
                            continue  # The corresponding action already carries this correction.
                        diagnostic = task.get('reason') in ('previs_runtime_validation_failed', 'previs_measurement_unconfirmed')
                        if (task.get('reason') == 'previs_runtime_validation_failed'
                                and task.get('kind') in ('contact', 'unresolved_execution_input')
                                and set(task) <= {'kind', 'reason', 'implementation', 'completionTarget', 'subjects'}):
                            continue  # Untargeted audit flags have no model instruction.
                        task = {key: value for key, value in task.items() if not (
                            (diagnostic and key in ('reason', 'implementation'))
                            or (key == 'completionTarget' and value == 'final_video_model'))}
                        if task not in compact_tasks:
                            compact_tasks.append(task)
                        continue
                    if (task.get('kind') == 'unresolved_execution_input' and isinstance(detail, dict)
                            and detail.get('reason') == 'initial_facing_reference_unresolved'
                            and detail.get('after') is None and not detail.get('candidates')
                            and set(detail) <= {'path', 'before', 'after', 'reason', 'status', 'allowedObjectIds', 'candidates'}):
                        detail = {'미확정 초기 방향': detail.get('before'), '대상 경로': detail.get('path')}
                    excluded = {'kind', 'subjects', 'detail', 'value', 'implementation', 'completionTarget'}
                    extras = {k: v for k, v in task.items() if k not in excluded}
                    if task.get('completionTarget') not in (None, 'final_video_model'):
                        extras['completionTarget'] = task['completionTarget']
                    if task.get('implementation') not in (None, 'unknown', 'unverified'):
                        extras['implementation'] = task['implementation']
                    if task.get('value') is not None and detail is not None:
                        extras['value'] = task['value']
                    values = [task.get('kind'), task.get('subjects'), detail if detail is not None else task.get('value')]
                    while values and values[-1] is None:
                        values.pop()
                    if extras:
                        values.append(extras)
                    lines.append(encode(values))
                if compact_tasks:
                    specific = {(tuple(task.get('time') or ()), tuple(task.get('subjects') or ()), task.get('target'))
                                for task in compact_tasks if task.get('kind') == 'contact'
                                and (task.get('detail') or task.get('action'))}
                    compact_tasks = [task for task in compact_tasks if not (
                        task.get('kind') == 'contact' and set(task) == {'kind', 'time', 'subjects', 'target'}
                        and (tuple(task['time']), tuple(task['subjects']), task['target']) in specific)]
                    lines.append(compact_rows(compact_tasks, ('kind', 'time', 'subjects', 'target', 'action', 'detail', 'value'),
                                              '종류|초|주체|대상|행동|상세|값|추가'))
                data.pop('unresolvedCore')
                if data.get('completionRule', '').startswith('Complete unresolvedCore and pending action/flow tasks.'):
                    if any(task.get('sourceCards') or task.get('reason') == 'source_scenes_unrepresented'
                           for task in tasks):
                        data['completionRule'] = '누락 씬만 원본 순서대로 재배분(명시 시간 유지). sourceCards는 0부터.'
                    else:
                        data['completionRule'] = '확정 시간·컷·배역·음성 유지.'
                tasks = None
            if isinstance(tasks, list) and tasks and all(isinstance(item, dict) for item in tasks):
                lines.append('확정 연출을 유지하며 미해결 항목만 보완.')
                lines.append(table(data.pop('unresolvedCore'), ('kind', 'subjects', 'target', 'time', 'value', 'detail')))
                rule = data.get('completionRule', '')
                if rule.startswith('Complete unresolvedCore and pending action/flow tasks.'):
                    data['completionRule'] = ('미구현 행동·전환 보완. 확정 시간·컷·카메라·배역·음성 유지. 누락 씬에만 원본 순서로 임시 시간 재배분. sourceCards는 0부터.')
            if data:
                if replicate_mp4 and set(data) <= {'propRule', 'completionRule'}:
                    lines.extend(data.values())
                    data.clear()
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

def seedance_final_sections(sections, *, revision=2, full_mp4=False):
    """Render verified cues and persistent appearance once for Seedance."""
    import json
    import re

    by_name = {row['name']: row['text'].split('\n', 1)[1] for row in sections}
    reference = by_name.get('references', '')
    media_roles = full_mp4 and revision >= 4
    duration_match = re.search(r'^Output ([\d.]+)s\b', reference, re.M)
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
    image_owned_appearance = set()
    replicate_mp4 = media_roles and revision >= 6
    result = []
    # Evaluate whole-run appearance ownership before formatting the cast rows.
    work = sorted(sections, key=lambda row: row['name'] != 'appearance_timeline') if media_roles else sections
    for row in work:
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
            if full_mp4:
                body = body.replace('Events apply to every listed object.', '그룹은 전원 적용.')
            if replicate_mp4:
                wording = {
                    'Video 1의 동선·자세·동작 순서·카메라 유지, 외형·세부 연기 개선. 재연출 금지.':
                        '[Video1]의 동선·자세·동작 순서·카메라 유지, 외형·세부 연기 개선. 재연출 금지.',
                    'No asset sheets, split panels or headless bodies on screen. Render each linked actor complete.':
                        '에셋 시트·분할 화면·머리 없는 신체 금지. 연결 인물은 온전하게.',
                    'Where they conflict, bound CAST ASSETS images take priority for appearance over Video 1 and story descriptions. Keep resolved wardrobe and hairstyle changes.':
                        '외형 충돌 시 연결 에셋 우선. 확정 의상·헤어 변경 유지.',
                    'Reconstruct moments flagged by previs validation from the user request. Use the preview only where it agrees with those directions.':
                        '검증에서 표시한 구간은 원문으로 보완. 프리비즈와 충돌하면 원문 우선.',
                }
                body = '\n'.join(wording.get(line, line) for line in body.splitlines())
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
                if media_roles and line == fixed_short[3]:
                    line = ('대역 대신 연결 이미지의 얼굴·외형 사용. 명시된 헤어·의상 변경 우선. '
                            '시트는 같은 인물. 배경의 빛·원근에 맞춰 배치.')
                lines.append(line)
            if replicate_mp4:
                compact_policy = {
                    fixed_short[0]: '최신 지시·인원·타이밍·방향·스타일 우선. 접지·접촉·관절 자연스럽게. 요청 외 인물·사건·자막 금지, 기존 표지 유지.',
                    fixed_short[1]: '인물별 반응. 동시 동작·정지 유지, 임의 반복 금지.',
                    fixed_short[4]: '장소·시대·스타일 준수. 배경 미지정 시 한국 분위기.',
                    '대역은 대응 에셋으로 교체. 시트는 한 인물의 여러 시점. 배역 설명보다 에셋 얼굴·나이·성별 우선. 적용 의상·헤어 유지. 배경은 참조의 장소·빛·분위기에 맞춰 배치와 원근 재구성.':
                        '대역은 연결 에셋으로 교체(얼굴·나이·성별 우선). 시트는 한 인물의 여러 시점. 의상·헤어 유지. 배경 참조의 장소·빛·분위기·원근 유지.',
                }
                lines = [compact_policy.get(line, line) for line in lines]
            body = '\n'.join(lines)
        elif name == 'user_context':
            prefix = 'NON-SPOKEN CONTEXT: source intent for listed unresolvedCore tasks only; preserve other confirmed direction.\n'
            if body.startswith(prefix):
                body = '미해결 보완 참고(발화 금지). 확정 연출 유지.\n' + body.removeprefix(prefix)
            body = body.replace('LATEST USER REQUEST\n아래 장면 순서대로 숏폼 프리비즈를 만들어 주세요.\n\n',
                                'LATEST USER REQUEST\n', 1)
        elif name == 'voice_dialogue' and full_mp4 and not cue_separator and 'NO SPEECH INTERVALS\n' in body:
            intro, tail = body.split('\n', 1)
            if intro == ('지정 대사·가사만 원문대로 발화. 화자·횟수·순서·타이밍·음색·립싱크 유지. 지시문은 발화 금지. '
                         '지정 언어 우선, 기본 한국어(명시적 외국인은 영어). 제공 음원·무음·연기·겹침 유지. 미요청 음향 금지.') \
                    and tail.startswith('NO SPEECH INTERVALS\n') and len(tail.splitlines()) == 2:
                body = '아래 구간 발화 없음. 지시문·내레이션 발화 금지. 요청 음향·무음 유지.\n' + tail
                if media_roles and duration_match:
                    marker = 'NO SPEECH INTERVALS\n'
                    intervals = json.loads(tail.removeprefix(marker))
                    duration = float(duration_match[1])
                    end = 0
                    for start, stop in sorted(intervals):
                        if not 0 <= start <= end or stop < start:
                            break
                        end = max(end, stop)
                    else:
                        if end == duration:
                            body = body.split(marker, 1)[0] + marker + encode([[0, int(duration) if duration.is_integer() else duration]])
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
            _, separator, payload = body.partition('\n[')
            if separator:
                notes = json.loads('[' + payload)
                if all(note.get('utteranceId') in utterance_numbers and
                       set(note) <= {'cue', 'speakers', 'utteranceId', 'deliveryContext'} for note in notes):
                    grouped = {}
                    lines = ['연기 지시(읽지 않음). 번호는 대사 순번.']
                    for note in notes:
                        number = utterance_numbers[note['utteranceId']]
                        if revision < 2:
                            if note.get('speakers') != cues[number - 1].get('speakers'):
                                break
                            lines.append(f"{number}: {note['deliveryContext']}")
                            continue
                        if (not note.get('speakers') or not set(note['speakers']) <= set(cues[number - 1]['speakers'])
                                or note.get('cue', number) != number):
                            break
                        key = (number, note['deliveryContext'])
                        grouped.setdefault(key, set()).update(note['speakers'])
                    else:
                        for (number, text), speakers in grouped.items():
                            members = cues[number - 1]['speakers']
                            scoped_members = alias_ids([actor for actor in members if actor in speakers])
                            scope = ' ' + ','.join(scoped_members) if speakers != set(members) else ''
                            lines.append(f'{number}{scope}: {text}')
                        body = '\n'.join(lines)
        elif name == 'cast_assets':
            cast = json.loads(body)
            projected = []
            for actor in cast:
                if 'id' not in actor:
                    if media_roles and actor.get('image') and actor.get('referenceUse') == 'atmosphere':
                        actor.pop('appearance', None)
                    if revision < 2 or actor.get('image') or actor.get('label') or set(actor) - {'referenceRole', 'label'}:
                        projected.append(actor)
                    continue
                actor = dict(actor)
                actor['id'] = aliases.get(actor['id'], actor['id'])
                voice = actor.get('voice')
                appearance = actor.get('appearance')
                if media_roles and actor.get('images'):
                    if re.fullmatch(r'[\w.()-]+\.(?:png|jpe?g|webp|avif|gif)', actor.get('label', ''), re.I):
                        actor.pop('label')
                    if isinstance(appearance, dict):
                        appearance = dict(appearance)
                        ref = appearance.get('identityReference', '')
                        if ref == ('supplied Image ' + ', '.join(map(str, actor['images'])) +
                                   '; preserve facial identity and unmodified features'):
                            appearance.pop('identityReference')
                        if actor['id'] in image_owned_appearance:
                            for field in ('description', 'hair', 'clothing'):
                                appearance.pop(field, None)
                        actor['appearance'] = appearance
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
                columns = ('id', '[ImageN]', 'label', 'appearance', 'voice') if replicate_mp4 else fields
                body = '/'.join(columns) + '\n' + '\n'.join(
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
            if replicate_mp4:
                lines[0] = lines[0].replace('id/label/kind/presence/screen/facingCamera/extras',
                                            '객체/이름/종류/가시성/화면/방향/추가')
                for index, line in enumerate(lines[1:], 1):
                    if line.startswith('['):
                        cells = json.loads(line)
                        while cells and cells[-1] is None:
                            cells.pop()
                        lines[index] = encode(cells)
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
            whole_run = (duration_match is not None and len(data.get('scenes', [])) == 1
                         and data['scenes'][0].get('time') == [0, float(duration_match[1])])
            legacy_redundant = (not data.get('changes') and isinstance(states, list) and states
                    and len({state.get('object') for state in states}) == len(states)
                    and all(state.get('appearanceAuthority') == 'registered_asset'
                            and state.get('descriptionFromCast') == state.get('object')
                            and isinstance(cast.get(state['object']), dict)
                            and all(cast[state['object']].get(k) == v
                                    for k, v in (state.get('appearance') or {}).items())
                            and set(state) <= {'id', 'object', 'appearance', 'appearanceAuthority', 'descriptionFromCast'}
                            for state in states))
            if (revision < 2 and legacy_redundant) or (revision >= 2
                    and not data.get('changes') and isinstance(states, list) and states and whole_run
                    and len(data['scenes'][0].get('objects', [])) == len(states)
                    and len({state.get('object') for state in states}) == len(states)
                    and all(state.get('descriptionFromCast', state['object']) == state['object']
                            and state.get('appearanceAuthority') in (
                                (None, 'registered_asset', 'asset_identity_prompt_style') if media_roles
                                else (None, 'registered_asset'))
                            and isinstance(cast.get(state['object']), dict)
                            and all(cast[state['object']].get(k) == v
                                    for k, v in (state.get('appearance') or {}).items())
                            and any(row == {'object': state['object'], 'state': state['id']}
                                    for row in data['scenes'][0].get('objects', []))
                            and set(state) <= {'id', 'object', 'appearance', 'appearanceAuthority', 'descriptionFromCast'}
                            for state in states)):
                if media_roles:
                    image_owned_appearance.update(state['object'] for state in states
                                                  if state.get('appearanceAuthority') == 'registered_asset')
                body = ''
        elif name in ('key_actions', 'state_continuity') and cues and not replicate_mp4:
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
        if full_mp4 and name == 'state_continuity':
            body = body.replace('초기 상태 유지, 표본 가시성은 관측값.\n', '', 1)
            body = body.replace('동시 동작·순서·접촉·소지 유지. 동선·가시성은 Video 1 기준.',
                                '초기 상태·동시 동작·접촉·소지 유지. 동선·가시성은 Video 1 기준.', 1)
            if media_roles:
                lines = body.splitlines()
                if lines[-1].startswith('{'):
                    state = json.loads(lines[-1])
                    if (set(state) == {'completionRule'}
                            and state['completionRule'].startswith('Complete unresolvedCore and pending action/flow tasks.')
                            and '미해결 항목 보완' not in body):
                        # Action/flow annotations already ask for their pending
                        # items; keep the rule for missing scenes if marked.
                        pending_text = by_name.get('key_actions', '') + by_name.get('scene_flow', '')
                        if not any(key in pending_text for key in ('sourceCards', 'source_scenes_unrepresented')):
                            body = '\n'.join([*lines[:-1], '표시된 미구현 항목만 보완. 확정 시간·컷·카메라·배역·음성 유지.'])
        if full_mp4 and name == 'appearance_timeline' and body:
            appearance = json.loads(body)
            if appearance.get('rule') == (
                'States persist across cuts. Keep asset identity; apply only explicit styling changes. '
                'Unbound roles follow prompt appearance. descriptionFromCast refers to CAST ASSETS.'
            ):
                appearance['rule'] = '컷 간 외형 유지. 지정 변경만 반영. 미연결 배역은 텍스트 외형, descriptionFromCast는 CAST ASSETS 기준.'
                body = encode(appearance)
        if body:
            result.append({**row, 'text': header + '\n' + body})
    if media_roles:
        order = {row['name']: index for index, row in enumerate(sections)}
        result.sort(key=lambda row: order[row['name']])
    if replicate_mp4 and aliases:
        opening = next((row['text'] for row in result if row['name'] == 'opening'), '')
        named = {fields[0] for line in opening.splitlines()[2:] if line.startswith('[')
                 and len(fields := json.loads(line)) > 1 and fields[1]}
        for row in result:
            if row['name'] != 'references':
                continue
            lines = row['text'].splitlines()
            other = '\n'.join(item['text'] for item in result if item is not row)
            kept = [f'{alias}={ident}' for ident, alias in aliases.items() if alias not in named or ident in other]
            row['text'] = '\n'.join('ID: ' + ', '.join(kept) if line.startswith('ID: ') else line
                                    for line in lines if kept or not line.startswith('ID: '))
    return result
