"""Server-side execution evidence checks; no model calls or Blender code expansion."""
from copy import deepcopy
from collections import Counter
import math
import re
from ..resources.scene_props import CATALOG, scene_prop_parts
from ..scenario.action_words import BLOCKING_WORDS
from .object_union import _mentions, REFERENCE_NOUNS
from .scene_contract import action_channel
from ..resources.scene_motion import PROP_ACTIONS, sample_track, human_pose, face_camera_yaw, scene_is_gaze, rebase_motion_position


def _history_rows(history):
    if isinstance(history,dict):
        if 'before' in history and 'after' in history and history.get('reason'):yield history
        for value in history.values():yield from _history_rows(value)
    elif isinstance(history,(tuple,list)):
        for value in history:yield from _history_rows(value)


def _correction_for(before, after, field, history):
    # Replay complete, identity-matched receipts before falling back to a single-field receipt.
    rows=[r for r in _history_rows(history) if isinstance(r.get('before'),dict) and isinstance(r.get('after'),dict)]
    keys=list(dict.fromkeys(['subject','action','sourceBeat','start','end','position','yaw','target',field]))
    queue=[(before,[])];seen=set()
    while queue and len(seen)<256:
        current,reasons=queue.pop(0);signature=repr([(k,current.get(k)) for k in keys])
        if signature in seen:continue
        seen.add(signature)
        if reasons and all(current.get(k)==after.get(k) for k in keys):return ' -> '.join(reasons)
        for row in rows:
            if row.get('subject')==before['subject'] and all(row['before'].get(k)==current.get(k) for k in keys):
                queue.append((row['after'],reasons+[row['reason']]))
    for row in _history_rows(history):
        if row.get('subject')!=before['subject']:continue
        a,b=row['before'],row['after']
        if isinstance(a,dict) and isinstance(b,dict):
            if (a.get('subject')==before['subject'] and a.get('action')==before['action'] and
                    a.get('start')==before.get('start') and a.get('end')==before.get('end') and
                    a.get(field)==before.get(field) and b.get(field)==after.get(field) and
                    a.get('sourceBeat')==before.get('sourceBeat')):return row['reason']
        elif row.get('field','').split('.')[-1]==field and a==before.get(field) and b==after.get(field):
            return row['reason']
    return None


def audit_execution_fields(expected, actual, corrections, source):
    from .contract_validation import execution_field_losses
    from .scene_contract import SCENE_SCHEMA
    issues=[];approved=[]
    for issue in execution_field_losses(expected,actual,SCENE_SCHEMA):
        match=re.match(r'(subjects|tracks)\[(\d+)\]\.(.+)',issue['path'])
        receipt=None
        if match and issue['kind']=='execution_condition_changed':
            row=expected[match[1]][int(match[2])];ident=row.get('id',row.get('subject'))
            receipt=next((r for r in _history_rows(corrections) if r.get('subject')==ident and r.get('field')==match[3]
                and r['before']==issue['before'] and r['after']==issue['after']
                and (not r.get('sourceQuote') or r['sourceQuote'] in source)),None)
        flow_match=re.fullmatch(r'scenes\[(\d+)\]\.continuity\.endStates\[(\d+)\]',issue['path'])
        if flow_match and issue['kind']=='execution_record_lost':
            scene_index,goal_index=map(int,flow_match.groups())
            goal=expected['scenes'][scene_index]['continuity']['endStates'][goal_index]
            receipt=next((r for r in _history_rows(corrections)
                if r['reason'] in ('nonspatial_goal_uses_ownership_track','nonspatial_goal_uses_motion_track') and isinstance(r.get('before'),dict)
                and goal.get('target') is None and all(r['before'].get(k)==goal.get(k)
                    for k in ('subject','position','target','sourceQuote'))
                and goal.get('sourceQuote') and goal['sourceQuote'] in source
                and any((r['reason']=='nonspatial_goal_uses_ownership_track' and t.get('ownership')=='transfer'
                    and t.get('target')==(r.get('prop') or goal['subject']) and t['subject']==r.get('owner'))
                    or (r['reason']=='nonspatial_goal_uses_motion_track' and t['subject']==goal['subject']
                        and t.get('target')==r.get('motionTarget') and (t.get('motion') or {}).get('reference')=='target')
                    for t in actual.get('tracks',[]))),None)
        if receipt:approved.append({**issue,'status':'corrected','reason':receipt['reason']})
        else:issues.append(issue)
    return {'passed':not issues,'issues':issues,'corrections':approved,'evidence':'execution_contract_fields_and_correction_history'}


def apply_dialogue_plan_changes(plan, changes):
    """Replay source-bound track replacements before comparing execution plans."""
    if not changes:
        return plan
    tracks=list(plan.get('tracks',[]))

    def identity(track):
        return tuple(track.get(field) for field in ('subject','sourceBeat','start','end'))

    for change in changes:
        keys={identity(track) for track in change['before']}
        matches=[track for track in tracks if track['action']=='speak' and identity(track) in keys]
        if len(matches)!=len(keys):
            continue
        tracks=[track for track in tracks if track not in matches]
        tracks.extend(track for track in change['after'] if track not in tracks)
    return {**plan,'tracks':sorted(tracks,key=lambda track:track['start'])}


def audit_action_plan(expected, actual, corrections=()):
    checks=[];issues=[]
    for old in expected.get('tracks',[]):
        if old['action']=='idle':continue
        candidates=[t for t in actual.get('tracks',[]) if t['subject']==old['subject'] and t['action']==old['action']
            and (old.get('sourceBeat') is None or t.get('sourceBeat')==old['sourceBeat'])
            and t['start']<old['end'] and t['end']>old['start']]
        if not candidates:
            issues.append({'kind': 'action_missing', **{key: old[key] for key in
                           ('subject', 'action', 'target', 'start', 'end', 'sourceBeat', 'sourceCard') if key in old}})
            continue
        new=min(candidates,key=lambda t:abs(t['start']-old['start'])+abs(t['end']-old['end']))
        fields=['start','end','target','bodyPart','tracking','hand','ownership','motion','headAngle','handPosition']
        if action_channel(old['action'],old.get('bodyPart')) in ('movement','posture'):fields+=['position','yaw']
        for field in fields:
            a,b=old.get(field),new.get(field)
            if field=='hand':a,b=a or 'right',b or 'right'
            if a==b:continue
            reason=_correction_for(old,new,field,corrections)
            row={'kind':'action_field_changed','subject':old['subject'],'action':old['action'],'sourceBeat':old.get('sourceBeat'),
                 'field':field,'before':deepcopy(a),'after':deepcopy(b),'status':'corrected' if reason else 'mismatch','correctionReason':reason}
            checks.append(row)
            if not reason:issues.append(row)
    return {'status':'mismatch' if issues else 'represented','checks':checks,'issues':issues,'evidence':'execution_plan_not_measurement'}


def _object_type(obj):
    if not obj:return None
    label=str(obj.get('label','')).lower()
    found=_mentions(label,include_unmodeled=True)
    return found[-1][0] if found else None


_SOURCE_BLOCKING_ACTIONS = (
    ('enter', r'들어(?:온다|간다|와|오며|가며)|입장(?:한다|하며|하고)', ('walk', 'run', 'move')),
    ('exit', r'(?<![가-힣])나(?:간다|가며|가고|갔다)|퇴장(?:한다|하며|하고)|(?:방|공간|객실|홀|무대)을\s+떠난다',
     ('walk', 'run', 'move')),
    ('approach', r'다가(?:간다|온다|가며|오며|가고)', ('walk', 'run', 'move')),
    ('wave', r'(?:손인사(?:를)?\s*(?:하|건네)|(?:손|오른손|왼손|양손)(?:을|를)?\s*(?:[가-힣]+게\s+){0,2}흔(?:든다|들며|들어|들고|들었다))',
     ('wave', 'wave_both')),
    ('point', r'가리(?:킨다|키며|키고|켜)', ('point',)),
    ('head_touch', r'(?:뒷머리|머리)(?:를|을)?\s*긁(?:적|는|는다)|\bscratch(?:es|ing)?\s+(?:his|her|their)\s+head\b',
     ('touch_head',)),
    ('reaction', r'움찔(?:하|했|한다|하며)|깜짝\s+놀(?:란다|라|랐다)', ('surprised',)),
) + tuple((kind, pattern, actions) for kind, _, pattern, actions in BLOCKING_WORDS)
_SOURCE_ACTOR = re.compile(r'(?<![\w-])([가-힣A-Za-z0-9_-]+(?:[ \t]+[A-Za-z0-9]+)?)(?:은|는|이|가)[ \t]+')
_SOURCE_NEGATION = re.compile(r'않|금지|말라고|하지\s*말|(?:^|\s)안\s+|동작을\s*생략')
_SOURCE_STAGING = re.compile(r'(?im)^\s*(?:[-*]\s*)?(?:씬|장면)\s*연출\s*[:：]')
_TRAVEL_ENDINGS = (r'(?:돌아(?:가(?:다|고|며|는)|간다|오(?:다|고|며|는)|온다)|되돌아(?:간다|온다)|가(?:다|고|며|서|다가|기|는)|간(?:다|다고| 뒤| 후)|갔(?:다|다가|고)|'
                   r'오(?:다|고|며|다가|는)|온(?:다|다고| 뒤| 후)|왔(?:다|다가|고)|'
                   r'나가(?:다|고|며|는)|나간다|들어가(?:다|고|며|는)|들어간다|도착(?:한|하|해))')
_RUN_KOREAN = (
    r'(?<![가-힣])(?:'
    rf'(?:달려|뛰어)\s*{_TRAVEL_ENDINGS}'
    r'|(?:달리|뛰)(?:다가|다|며|면서|고|기\s*시작(?:한|하|해)|는)'
    r'|(?:달린|뛴)(?:다고|다가|다|\s*뒤|\s*후)'
    r'|(?:전력\s*)?질주(?:한|하|해))')
_SOURCE_TRAVEL = re.compile(
    rf'(?P<run>{_RUN_KOREAN}'
    r'|\b(?:runs?|running|sprints?|sprinting|dashes)\s+(?:toward|to\b|away|across|along|out|into|down|up))'
    rf'|(?P<walk>(?<![가-힣])(?:걸어\s*{_TRAVEL_ENDINGS}|걷(?:는다|다가|고|는|기\s*시작)|걸으며)'
    r'|\b(?:walks?|walking)\s+(?:toward|to\b|away|across|along|out|into|down|up))', re.I)
_RUN_DIRECTION = re.compile(rf'{_RUN_KOREAN}|\b(?:run|runs|running|sprint(?:s|ing)?|dash(?:es|ing)?)\b', re.I)
_EXPLICIT_ORIGIN_RETURN = re.compile(
    r'(?:출발\s*(?:지점|위치|장소)|처음\s*(?:위치|자리)|원래\s*(?:위치|자리))'
    r'(?:으?로|까지)\s*(?:다시\s*)?(?:되?돌아(?:간다|온다|가며|오며)|복귀(?:한|하|해))'
    r'|\b(?:returns?|retraces?)\s+(?:back\s+)?to\s+(?:the\s+)?(?:starting point|original position)\b', re.I)
_LOCAL_OR_JUMP = re.compile(r'제자리(?:에서)?|폴짝|깡충|점프|뛰어\s*오르|한쪽\s*발로|\bin place\b', re.I)


_RETURN_TRAVEL = re.compile(
    r'(?:돌아가|돌아간|돌아오|돌아온|되돌아|\b(?:returns?|retraces?|doubles? back)\b)',
    re.I,
)
_TRAVEL_STOP = re.compile(
    r'멈(?:춘|추|춰)|정지(?:하|한|해)|\b(?:stops?|comes? to a halt)\b', re.I,
)


def travel_stops_in_card(source, card, subject, subjects):
    from .scene_execution_links import _mentions_entity
    from ..scenario.sections import mask_dialogue
    from .scene_intent import source_scene_sections

    cards = source_scene_sections(source)
    text = cards[card]['text'] if 0 <= card < len(cards) else source
    body = _SOURCE_STAGING.split(mask_dialogue(text), maxsplit=1)[0]
    people = [obj for obj in subjects if obj['kind'] == 'human']
    return any(_TRAVEL_STOP.search(line) and not _SOURCE_NEGATION.search(line)
               and (len(people) == 1 or any(obj['id'] == subject and _mentions_entity(line, obj)
                                          for obj in people))
               for line in re.split(r'[.!?。\n]+', body))


def describes_running(text):
    """Recognize explicit run wording without treating a jump as translation."""
    return bool(_RUN_DIRECTION.search(text) and not _LOCAL_OR_JUMP.search(text)
                and not _SOURCE_NEGATION.search(text) and not re.search(r'\b(?:not|never)\b', text, re.I))


def source_locomotion_events(source, subjects):
    """Trace explicit translation verbs independently of model-authored tracks."""
    from ..scenario.contract import scene_directive
    from ..scenario.sections import mask_dialogue
    from .scene_intent import source_scene_sections
    from .scene_relations import object_reference_candidates
    from .scene_execution_links import _mentions_entity

    people = [row for row in subjects if row.get('kind') == 'human' and row.get('required', True)]
    grounded_actors = [row for row in subjects if row.get('kind') in ('human', 'quadruped')
                       and row.get('required', True)]
    sections = source_scene_sections(source) or [{'text': str(source or '')}]
    seen = Counter()
    for card, section in enumerate(sections):
        text = _SOURCE_STAGING.split(section['text'], maxsplit=1)[0]
        for clause in re.finditer(r'[^.!?。;,\r\n]+', mask_dialogue(text)):
            body = clause[0]
            directive = scene_directive(body.strip().removeprefix('- ').removeprefix('* '))
            if (directive and directive[0] != 'action') or re.match(
                r'\s*(?:#{1,6}\s*|(?:씬|장면)\s*\d|(?:카메라|음향|효과음|대사|발성)\s*[:：])', body
            ):
                continue
            if origin_return := _EXPLICIT_ORIGIN_RETURN.search(body):
                if not _SOURCE_NEGATION.search(body) and not _LOCAL_OR_JUMP.search(body):
                    named = [actor['id'] for actor in grounded_actors
                             if _mentions_entity(body[:origin_return.start()], actor)]
                    if not named:
                        mentions = list(_SOURCE_ACTOR.finditer(body[:origin_return.start()]))
                        if mentions:
                            matches = object_reference_candidates(grounded_actors, mentions[-1][1], kind='human')
                            if len(matches) == 1:
                                named = list(matches)
                    if not named and len(grounded_actors) == 1 and not _SOURCE_ACTOR.search(body[:origin_return.start()]):
                        named = [grounded_actors[0]['id']]
                    for actor in named:
                        action = 'run' if _RUN_DIRECTION.search(body) else 'walk'
                        event_key = card, actor, action
                        seen[event_key] += 1
                        yield {'eventId': f'travel_{card}_{actor}_{action}_{seen[event_key]}',
                               'sourceCard': card, 'subject': actor, 'action': action,
                               'acceptableActions': [action, 'move'], 'sourceQuote': body.strip(),
                               'returnToOrigin': True}
                    if named:
                        continue
            for verb in _SOURCE_TRAVEL.finditer(body):
                left = body[:verb.start()]
                right = body[verb.end():]
                if (_SOURCE_NEGATION.search(right[:36])
                        or re.search(r'(?:^|\s)안\s*$|\b(?:not|never)\s*$|제자리(?:에서)?\s*$', left, re.I)
                        or (_LOCAL_OR_JUMP.search(body) and verb.lastgroup == 'run')
                        or re.search(r'^\s*(?:않|지\s*말|(?:는\s*)?(?:시늉|척)|\s*in place\b)', right, re.I)):
                    continue
                matches = list(_SOURCE_ACTOR.finditer(left))
                named = [ids for match in matches
                         if (ids := object_reference_candidates(people, match[1], kind='human'))]
                actor_ids = named[-1] if named else set()
                if not actor_ids and len(people) == 1:
                    # An explicit other name is ambiguous. Bare action lines and the
                    # generic lead role can safely refer to the only registered actor.
                    if (not matches and (not left.strip() or directive or re.search(r'[가-힣]', left))
                            or matches and matches[-1][1] in ('주인공', '인물', '배역', '그녀', '그', '사람')):
                        actor_ids = {people[0]['id']}
                if not actor_ids and not matches:
                    label = left.strip().split()[-1:]  # English "Mina runs to the door".
                    if label:
                        actor_ids = object_reference_candidates(people, label[0], kind='human')
                if len(actor_ids) != 1:
                    continue
                actor, action = next(iter(actor_ids)), verb.lastgroup
                quote = text[clause.start():clause.end()].strip()
                key = card, actor, action
                seen[key] += 1
                from .common_scene_adapter import _source_movement_target
                target = _source_movement_target(
                    {'subject': actor, 'motion': {'evidence': quote}},
                    {row['id']: row for row in subjects}, source)
                side_reference = None
                if not target and action in ('walk', 'run', 'move'):
                    side = re.search(r'옆(?:을|으로|에서)?[ \t]*$|\b(?:beside|alongside)\s+(.+)$', left, re.I)
                    english_side = re.match(r'\s+(?:beside|alongside)\s+([^,.;]+)', right, re.I)
                    if side or english_side:
                        phrase = english_side[1] if english_side else side[1] or left[:side.start()]
                        close = [row['id'] for row in subjects if row['kind'] == 'prop' and _mentions_entity(phrase, row)]
                        if len(close) == 1:
                            target = side_reference = close[0]
                yield {'eventId': f'travel_{card}_{actor}_{action}_{seen[key]}',
                       'sourceCard': card, 'subject': actor, 'action': action,
                       'acceptableActions': [action], 'sourceQuote': quote,
                       **({'target': target} if target else {}),
                       **({'sideReference': side_reference} if side_reference else {}),
                       **({'returnToOrigin': True} if not target and _RETURN_TRAVEL.search(quote) else {})}


def source_blocking_requirements(source, subjects):
    """Extract only explicit, named blocking actions from numbered scene prose."""
    from ..scenario.contract import scene_directive
    from ..scenario.sections import mask_dialogue
    from .scene_intent import source_scene_sections
    from .scene_relations import object_reference_candidates

    for card, section in enumerate(source_scene_sections(source)):
        text = _SOURCE_STAGING.split(section['text'], maxsplit=1)[0]
        masked = mask_dialogue(text)
        # Separate independent subjects within a sentence without treating an
        # object of a verb as the next actor.
        for clause in re.finditer(r'[^.!?。;,\n]+', masked):
            body = clause[0]
            directive = scene_directive(body)
            if (directive and directive[0] != 'action') or re.match(
                r'\s*(?:씬\s*연출|카메라|조명|음향|효과음|대사|발성)\s*[:：]', body
            ):
                continue
            mentions = [(m, ids) for m in _SOURCE_ACTOR.finditer(body)
                        if (ids := object_reference_candidates(subjects, m[1], kind='human'))]
            for index, (mention, ids) in enumerate(mentions):
                if len(ids) != 1:
                    continue
                end = mentions[index + 1][0].start() if index + 1 < len(mentions) else len(body)
                action_text = body[mention.end():end]
                matches = [(match.start(), label, actions) for label, pattern, actions in _SOURCE_BLOCKING_ACTIONS
                           if (match := re.search(pattern, action_text))
                           and not _SOURCE_NEGATION.search(action_text[match.end():])
                           and not re.search(r'(?:^|\s)안\s*$', action_text[:match.start()])]
                start_at, end_at = clause.start() + mention.start(), clause.start() + end
                for _, label, actions in sorted(matches):
                    yield {'sourceCard': card, 'subject': next(iter(ids)), 'action': label,
                           'acceptableActions': list(actions), 'sourceQuote': text[start_at:end_at].strip()}


def source_handover_requests(text, actors, props):
    from ..scenario.sections import mask_dialogue
    from .scene_execution_links import _mentions_entity

    for sentence in re.split(r'[.!?。;\n]+', mask_dialogue(text)):
        if not re.search(r'건네|건넨|건낼|전달(?:하|해|한)|\b(?:hands? over|passes? to)\b', sentence, re.I):
            continue
        if _SOURCE_NEGATION.search(sentence) or re.search(r'시늉|척|싶', sentence):
            continue
        receivers = [actor for actor in actors if re.search(
            re.escape(actor['label']) + r'\s*(?:에게|한테|께)(?![가-힣])', sentence)]
        if len(receivers) != 1:
            continue
        receiver = receivers[0]
        donors = [actor for actor in actors if actor['id'] != receiver['id'] and _mentions_entity(sentence, actor)]
        objects = [obj for obj in props if _mentions_entity(sentence, obj)]
        direct = [obj for obj in objects if re.search(re.escape(obj['label']) + r'\s*(?:을|를)(?![가-힣])', sentence)]
        if len(direct) == 1:
            objects = direct
        if len(donors) == len(objects) == 1:
            yield sentence.strip(), donors[0]['id'], receiver['id'], objects[0]['id']


def _source_prop_displacement(text, actors, props):
    from ..scenario.sections import mask_dialogue
    from .object_union import numbered_cast_group_members
    from .scene_execution_links import _mentions_entity

    motions = re.compile(r'(?P<roll>굴리|굴려)|(?P<push>밀어|밀고|민다|미는)|'
                         r'(?P<pull>끌어|끌고|당겨|당긴다)')
    for sentence in re.split(r'[.!?。;\n]+', mask_dialogue(text)):
        if _SOURCE_NEGATION.search(sentence):
            continue
        for match in motions.finditer(sentence):
            before = sentence[:match.start()]
            candidates = [prop for prop in props if re.search(
                re.escape(prop['label']) + r'\s*(?:을|를)(?![가-힣])', before)]
            if len(candidates) != 1:
                continue
            # The same verb can describe a position adjustment or opening an
            # attached part. A separate physical move needs positive travel.
            if match.lastgroup != 'roll' and not re.search(
                    r'멈추|멈춘|옮기|옮겨|이동|까지|쪽으로|옆에|앞에', sentence[match.end():]):
                continue
            actor_ids = numbered_cast_group_members(before, actors)
            actor_ids.update(actor['id'] for actor in actors if _mentions_entity(before, actor))
            if actor_ids:
                yield sentence.strip(), [actor['id'] for actor in actors if actor['id'] in actor_ids], \
                    candidates[0]['id'], match.lastgroup


def initial_direction_evidence(source, cards, registry):
    """Collect concise, source-backed planning cues for the first design request."""
    from ..scenario.sections import mask_dialogue
    from .object_union import contextual_gaze_targets, cross_card_handheld_uses
    from .scene_intent import _camera_source_lines, authored_entrance_cards
    from .scene_relations import object_reference_candidates

    subjects = [row for row in registry if row.get("required")]
    actors = [row for row in subjects if row.get("kind") == "human"]
    texts = [card["text"] for card in cards]
    cues = {}

    def add(card, kind, quote, **fields):
        quote = quote.strip()
        if not 0 <= card < len(texts) or not quote or len(quote) > 240 or quote not in texts[card]:
            return
        entries = cues.setdefault(card, [])
        entry = {"kind": kind, "sourceQuote": quote, **fields}
        if len(entries) < 12 and entry not in entries:
            entries.append(entry)

    for row in source_pass_by_requests(source, actors):
        add(row["sourceCard"], "pass_by", row["sourceQuote"], actor=row["subject"], target=row["target"])
    for label, uses in cross_card_handheld_uses(source).items():
        items = object_reference_candidates(subjects, label, kind="prop")
        if len(items) == 1:
            item = next(iter(items))
            for card, quote, _ in uses:
                add(card, "same_item_across_cards", quote, object=item)
    entrances = authored_entrance_cards(texts, actors)
    for card, text in enumerate(texts):
        for quote in _camera_source_lines(text):
            add(card, "camera", quote)
        for quote, giver, recipient, item in source_handover_requests(
                text, actors, [row for row in subjects if row.get('kind') == 'prop']):
            add(card, "physical_handover", quote, giver=giver, receiver=recipient, object=item,
                completion="receiver holds the same prop after the giver releases it")
        for quote, participants, item, motion in _source_prop_displacement(
                text, actors, [row for row in subjects if row.get('kind') == 'prop']):
            add(card, "physical_prop_travel", quote, participants=participants, object=item, operation=motion,
                completion="the prop itself reaches its stated destination or moves in the stated direction")
        if len(actors) == 1:
            for clause in re.split(r"[.!?\n]", mask_dialogue(_SOURCE_STAGING.split(text, maxsplit=1)[0])):
                labels = set(contextual_gaze_targets(clause).values())
                if not _SOURCE_NEGATION.search(clause):
                    labels.update(match[1] for match in re.finditer(
                        r'([가-힣]+?)(?:을|를)\s*(?:바라(?:보|본|볼|봤)|응시)', clause))
                for label in sorted(labels):
                    targets = object_reference_candidates(subjects, label, kind="prop")
                    if len(targets) == 1:
                        add(card, "gaze", clause, actor=actors[0]["id"], target=next(iter(targets)))

    result = {}
    if cues:
        result["sceneCues"] = [{"card": card, "cues": cues[card]} for card in sorted(cues)]
    if entrances:
        result["laterEntrances"] = [{"actor": actor, "firstEntranceCard": card} for actor, card in entrances.items()]
    return result


def source_required_events(source, subjects):
    """Trace explicit actions and named prop use without inventing a wearer or prerequisite."""
    from ..scenario.sections import mask_dialogue
    from .scene_intent import operation_closeup_requested, source_scene_sections
    from .scene_relations import object_reference_candidates

    events = list(source_blocking_requirements(source, subjects))
    people = [row for row in subjects if row.get("kind") == "human" and row.get("required", True)]
    for card, section in enumerate(source_scene_sections(source)):
        body = _SOURCE_STAGING.split(section["text"], maxsplit=1)[0]
        # Generated cards can place an actor-less blocking instruction below the
        # staging heading. Its performer is unambiguous in a single-person cast.
        if len(people) == 1:
            from ..scenario.contract import scene_directive
            prose = list(re.split(r'[.!?。;\n]+', mask_dialogue(body)))[1:]
            directives = [line for line in mask_dialogue(section['text']).splitlines()
                          if (directive := scene_directive(line)) and directive[0] == 'action']
            for line in (*prose, *directives):
                if _SOURCE_NEGATION.search(line):
                    continue
                for label, pattern, actions in _SOURCE_BLOCKING_ACTIONS:
                    match = re.search(pattern, line)
                    if match and label in ('enter', 'exit', 'approach'):
                        subjects_in_clause = list(_SOURCE_ACTOR.finditer(line[:match.start()]))
                        if subjects_in_clause and not object_reference_candidates(
                                people, subjects_in_clause[-1][1], kind='human'):
                            continue
                    if match and not any(e['sourceCard'] == card and e['action'] == label for e in events):
                        events.append({'sourceCard': card, 'subject': people[0]['id'], 'action': label,
                                       'acceptableActions': list(actions), 'sourceQuote': match[0]})
        detail_closeup = operation_closeup_requested(section["text"])
        for clause in re.finditer(r"[^.!?。;\n]+", mask_dialogue(body)):
            text = clause[0]
            if _SOURCE_NEGATION.search(text):
                continue
            for use in re.finditer(
                    r"(?<![가-힣])(?P<prop>[가-힣A-Za-z0-9_-]+)(?:을|를)\s*"
                    r"(?P<operation>누른다|누르며|누르고|눌러|조작한다|조작하며|조작하고)", text):
                if not detail_closeup and not use["operation"].startswith("조작"):
                    continue
                props = object_reference_candidates(subjects, use["prop"], kind="prop")
                if len(props) != 1:
                    continue
                owners = [ids for match in _SOURCE_ACTOR.finditer(text[:use.start()])
                          if (ids := object_reference_candidates(people, match[1], kind="human"))]
                actors = owners[-1] if owners else {row["id"] for row in people}
                if len(actors) == 1:
                    quote_end = clause.start() + use.end()
                    events.append({"sourceCard": card, "subject": next(iter(actors)), "target": next(iter(props)),
                                   "action": "prop_use", "acceptableActions": ["press_button", "hold", "reach", "push"],
                                   "sourceQuote": body[clause.start():quote_end].strip()})
    return [{"eventId": f"event_{index}", **row} for index, row in enumerate(events, 1)] + list(
        source_locomotion_events(source, subjects))


def required_event_coverage(events, direction, execution, *, source="", prefer_event_ids=False):
    """Track proxy coverage from the proposed beat to the compiled timeline."""
    from .scene_intent import non_owning_hand_action

    beats = direction.get("beats", ())
    tracks = execution.get("tracks", ())
    represented = set()
    compiled = set()
    results = []
    possession_gaps = {(row["sourceCard"], row["subject"], row["target"])
                       for row in _planned_possession_gaps(source, execution)}
    held_goals = {(shot.get("sourceCard", 0), goal["owner"], goal["prop"])
                  for shot in execution.get("scenes", ()) for goal in (shot.get("continuity") or {}).get("heldAfter", ())
                  if not non_owning_hand_action(goal.get("sourceQuote"))}
    for event in events:
        def matches(action):
            return (action.get("subject") == event["subject"] and action.get("action") in event["acceptableActions"]
                    and ("target" not in event or event["target"] in (action.get("target"), action.get("interactionTarget"))))

        explicit_beats = {index for req in direction.get("requirements", ())
                          if req.get("id") == event["eventId"] and isinstance(req.get("beats"), list)
                          for index in req["beats"] if type(index) is int} if prefer_event_ids else set()
        design_hits = [(index, action) for index, beat in enumerate(beats)
                       if beat.get("card", 0) == event["sourceCard"]
                       for action, entry in enumerate(beat.get("actions", ()))
                       if (index, action) not in represented and matches(entry)]
        design_hit = min(design_hits, key=lambda hit: hit[0] not in explicit_beats, default=None)
        track_hits = [index for index, track in enumerate(tracks)
                      if index not in compiled and track.get("sourceCard", 0) == event["sourceCard"]
                      and matches(track)]
        track_hit = min(track_hits, key=lambda index: tracks[index].get("sourceBeat") not in explicit_beats, default=None)
        if design_hit is not None:
            represented.add(design_hit)
        if track_hit is not None:
            compiled.add(track_hit)
        goal = event["sourceCard"], event["subject"], event.get("target")
        possession = ("missing" if goal in possession_gaps else "represented") if goal in held_goals else None
        results.append({**event, "design": "represented" if design_hit is not None else "missing",
                        "execution": "represented" if track_hit is not None else "missing",
                        **({"executionPossession": possession} if possession else {}),
                        **({"sourceBeat": design_hit[0]} if design_hit is not None else {}),
                        **({"trackIndex": track_hit, "interval": [tracks[track_hit]["start"], tracks[track_hit]["end"]]}
                           if track_hit is not None else {})})
    return results


def prior_travel_origin(plan, subject, start):
    for track in reversed(plan['tracks']):
        if (track['subject'] != subject or track['action'] not in ('walk', 'run', 'move')
                or track['end'] > start + 1e-6):
            continue
        from_point = sample_track(plan, subject, track['start'])['position']
        if math.dist(from_point[:2], track['position'][:2]) >= .12:
            # An approach to an acquisition support and subsequent departure
            # are one outbound sequence, starting before the approach.
            card = track.get('sourceCard', 0)
            pickup = next((row for row in plan['tracks'] if row['subject'] == subject
                           and row.get('sourceCard', 0) == card and row['action'] == 'hold'
                           and row.get('pickupSupport') and abs(row['end']-track['start']) < 1e-6), None)
            if pickup:
                approach = next((row for row in plan['tracks'] if row['subject'] == subject
                                 and row.get('sourceCard', 0) == card and row['action'] in ('walk','move')
                                 and row.get('target') == pickup['pickupSupport']
                                 and abs(row['end']-pickup['start']) < 1e-6), None)
                if approach:
                    return sample_track(plan, subject, approach['start'])['position']
            return from_point
    return None


def required_locomotion_checks(events, direction, execution, *, source='', runtime=None):
    """Prove source travel from root translation, never from the animation label."""
    travel = [row for row in events if row['eventId'].startswith('travel_')]
    rows = required_event_coverage(travel, direction, execution, source=source) if travel else []
    frames = ((runtime or {}).get('screenComposition') or {}).get('samples') or []
    passes = {(event['sourceCard'], event['subject'], event['target'])
              for event in source_pass_by_requests(source, execution.get('subjects', ()))}
    tracks = execution.get('tracks', ())
    for row in rows:
        interval = row.get('interval')
        row['trajectoryStatus'] = 'missing'
        if not interval:
            row['reason'] = 'locomotion_track_missing'
            continue
        start, end = interval
        track = tracks[row['trackIndex']]
        times = [start + (end - start) * index / 12 for index in range(13)]
        path = [sample_track(execution, row['subject'], time)['position'] for time in times]
        distance = sum(math.dist(a[:2], b[:2]) for a, b in zip(path, path[1:]))
        limit, preferred = (6., 3.2) if row['action'] == 'run' else (2.5, 1.4)
        row.update(startPosition=path[0], endPosition=path[-1], plannedDestination=track['position'],
                   path=[path[0], *track.get('motionPath', ()), path[-1]], distanceMetres=distance,
                   averageMetresPerSecond=distance / (end - start), minimumSeconds=max(2/24, distance / limit),
                   recommendedSeconds=max(2/24, distance / preferred))
        motion = track.get('motion') or {}
        target = row.get('target')
        passing = (row['sourceCard'], row['subject'], target) in passes
        approach = (not passing and target is not None and motion.get('reference') == 'target'
                    and motion.get('mode') in ('approach', 'slow')
                    and any(obj['id'] == target and obj['kind'] == 'human' for obj in execution['subjects']))
        if approach or passing:
            target_start = sample_track(execution, target, start)['position']
            target_end = sample_track(execution, target, end)['position']
            before_gap = math.dist(path[0][:2], target_start[:2])
            after_gap = math.dist(path[-1][:2], target_end[:2])
            row.update(targetStartPosition=target_start, targetEndPosition=target_end,
                       startTargetGapMetres=before_gap, endTargetGapMetres=after_gap)
        return_goal = prior_travel_origin(execution, row['subject'], start) if row.get('returnToOrigin') else None
        if return_goal is not None:
            row['returnOrigin'] = return_goal
        landmark = next((obj for obj in execution['subjects'] if obj['id'] == row.get('sideReference')), None)
        side_limit = max(landmark['size'][:2]) / 2 + 1.25 if landmark else None
        if landmark:
            row['plannedLandmarkGapMetres'] = math.dist(
                path[-1][:2], sample_track(execution, landmark['id'], end)['position'][:2])
        if distance < .12:
            row['reason'] = 'stationary_root'
        elif landmark and row['plannedLandmarkGapMetres'] > side_limit:
            row['reason'] = 'planned_landmark_out_of_range'
        elif return_goal is not None and math.dist(path[-1][:2], return_goal[:2]) > .25:
            row['reason'] = 'planned_return_not_reached'
        elif passing and not pass_by_crossed(path[0], target_start, path[-1], target_end):
            row['reason'] = 'planned_pass_by_not_completed'
        elif approach and (after_gap >= before_gap - .08 or
                           after_gap > max(1.4, (motion.get('distance') or 0) + .35)):
            row['reason'] = 'planned_approach_not_reached'
        elif end - start + 1e-6 < row['minimumSeconds']:
            row['reason'] = 'motion_window_too_short'
        else:
            row['trajectoryStatus'] = 'planned'
        if runtime is None or row['trajectoryStatus'] != 'planned':
            continue
        measured = [(sample['time'], obj['worldPosition']) for sample in frames
                    if start - 1e-6 <= sample['time'] <= end + 1e-6
                    for obj in sample.get('subjects', ()) if obj['id'] == row['subject'] and 'worldPosition' in obj]
        measured = sorted(dict(measured).items())
        if len(measured) < 2 or measured[0][0] > start + 1/24 + 1e-5 or measured[-1][0] < end - 1/24 - 1e-5:
            row.update(trajectoryStatus='unverified', reason='missing_boundary_samples')
            continue
        actual = [p for _, p in measured]
        observed = sum(math.dist(a[:2], b[:2]) for a, b in zip(actual, actual[1:]))
        row.update(measuredStart=actual[0], measuredEnd=actual[-1], measuredDistanceMetres=observed,
                   measuredAverageMetresPerSecond=observed / (measured[-1][0] - measured[0][0]))
        if observed < max(.08, distance * .55):
            row.update(trajectoryStatus='mismatch', reason='measured_travel_shortfall')
        elif math.dist(actual[-1][:2], path[-1][:2]) > max(.25, limit / 24 + .08):
            row.update(trajectoryStatus='mismatch', reason='measured_destination_mismatch')
        elif math.dist(actual[0][:2], path[0][:2]) > max(.25, limit / 24 + .08):
            row.update(trajectoryStatus='mismatch', reason='measured_origin_mismatch')
        elif landmark:
            last_frame = next((frame for frame in frames if frame['time'] == measured[-1][0]), {})
            mark = next((obj.get('worldPosition') for obj in last_frame.get('subjects', ())
                         if obj['id'] == landmark['id']), None)
            if mark is None:
                row.update(trajectoryStatus='unverified', reason='missing_measured_landmark')
            else:
                gap = math.dist(actual[-1][:2], mark[:2])
                row['measuredLandmarkGapMetres'] = gap
                row['trajectoryStatus'] = 'verified' if gap <= side_limit else 'mismatch'
                if gap > side_limit:
                    row['reason'] = 'measured_landmark_out_of_range'
        elif approach or passing:
            last_frame = next((frame for frame in frames if frame['time'] == measured[-1][0]), {})
            target_position = next((obj['worldPosition'] for obj in last_frame.get('subjects', ())
                                    if obj['id'] == target and 'worldPosition' in obj), None)
            if target_position is None:
                row.update(trajectoryStatus='unverified', reason='missing_measured_approach_target')
            elif passing:
                first_frame = next((frame for frame in frames if frame['time'] == measured[0][0]), {})
                target_origin = next((obj['worldPosition'] for obj in first_frame.get('subjects', ())
                                      if obj['id'] == target and 'worldPosition' in obj), None)
                if target_origin is None:
                    row.update(trajectoryStatus='unverified', reason='missing_measured_pass_by_target')
                elif pass_by_crossed(actual[0], target_origin, actual[-1], target_position):
                    row['trajectoryStatus'] = 'verified'
                else:
                    row.update(trajectoryStatus='mismatch', reason='measured_pass_by_not_completed')
            else:
                gap = math.dist(actual[-1][:2], target_position[:2])
                row['measuredEndTargetGapMetres'] = gap
                if gap > min(before_gap - .03, after_gap + .25):
                    row.update(trajectoryStatus='mismatch', reason='measured_approach_not_reached')
                else:
                    row['trajectoryStatus'] = 'verified'
        else:
            row['trajectoryStatus'] = 'verified'
    return rows


def locomotion_findings(rows, expected):
    return [{**row, 'kind': 'source_required_locomotion', 'category': 'action',
             'status': 'unverified' if row['trajectoryStatus'] == 'unverified' else 'mismatch'}
            for row in rows if row['trajectoryStatus'] != expected]


def source_blocking_gaps(source, design):
    tracks = design.get('tracks', ())
    available = set(range(len(tracks)))
    gaps = []
    for row in source_blocking_requirements(source, design.get('subjects', ())):
        card, actor = row['sourceCard'], row['subject']
        matching = next((i for i, track in enumerate(tracks) if i in available
                         and track.get('sourceCard') == card and track.get('subject') == actor
                         and track.get('action') in row['acceptableActions']), None)
        if matching is None:
            gaps.append({'kind': 'source_blocking_action_missing', 'status': 'missing',
                         'repairScope': 'action_dependency', **row})
        else:
            available.remove(matching)
    return gaps


def source_stop_dependencies(source, design):
    """Match an explicit stop followed by a named action to one actor's travel."""
    for req in source_blocking_requirements(source, design.get('subjects', ())):
        quote = req['sourceQuote']
        pattern = next(pattern for label, pattern, _ in _SOURCE_BLOCKING_ACTIONS if label == req['action'])
        occurrence = re.search(pattern, quote)
        if not occurrence or not re.search(r'멈춰\s*(?:서서|선\s*(?:뒤|후|다음))|멈춘\s*(?:후|뒤|다음)|정지한\s*(?:후|뒤|다음)', quote[:occurrence.start()]):
            continue
        tracks = [t for t in design.get('tracks', ()) if t.get('sourceCard') == req['sourceCard']
                  and t.get('subject') == req['subject']]
        gestures = [t for t in tracks if t['action'] in req['acceptableActions']]
        if len(gestures) != 1:
            continue
        gesture = gestures[0]
        travel = [t for t in tracks if t['action'] in ('walk', 'run', 'move') and t['start'] <= gesture['start']]
        if len(travel) == 1:
            yield travel[0], gesture, req


def source_pass_by_requests(source, subjects):
    """Recognize explicit named pass-by requests in older authored scenes."""
    from ..scenario.sections import mask_dialogue
    from .scene_execution_links import _mentions_entity
    from .scene_intent import source_scene_sections
    from .scene_relations import object_reference_candidates

    people = [row for row in subjects if row.get('kind') == 'human']
    for card, section in enumerate(source_scene_sections(source)):
        body = _SOURCE_STAGING.split(section['text'], maxsplit=1)[0]
        for match in re.finditer(r'[^.!?。;\n]+', mask_dialogue(body)):
            clause = match[0]
            action = re.search(r'옆(?:을|으로|에서)?\s+(?:\S+\s+){0,3}지나(?:쳐|가|간|갔|(?=\s|$))', clause)
            actor = _SOURCE_ACTOR.search(clause)
            if not action or not actor or actor.end() >= action.start() or _SOURCE_NEGATION.search(clause):
                continue
            actors = object_reference_candidates(people, actor[1], kind='human')
            targets = [row['id'] for row in people if row['id'] not in actors
                       and _mentions_entity(clause[actor.end():action.start()], row)]
            if len(actors) == len(targets) == 1:
                yield {'sourceCard': card, 'subject': next(iter(actors)), 'target': targets[0],
                       'sourceQuote': body[match.start():match.end()].strip()}


def pass_by_crossed(actor_start, target_start, actor_end, target_end):
    """Use the starting approach axis for both endpoints, including moving targets."""
    axis = [target_start[i] - actor_start[i] for i in (0, 1)]
    separation = math.hypot(*axis)
    if separation <= .1:
        return False
    travel = sum((actor_end[i] - actor_start[i]) * axis[i] for i in (0, 1)) / separation
    beyond = sum((actor_end[i] - target_end[i]) * axis[i] for i in (0, 1)) / separation
    return travel > .1 and beyond > .1


def _planned_possession_gaps(source, design):
    """Compare sparse authored goals with planned grip events, never measured contact."""
    from .scene_intent import non_owning_hand_action

    shots = design.get('scenes', ())
    if not any((shot.get('continuity') or {}).get('heldAfter') for shot in shots):
        return []
    holders = {(row['owner'], row['prop']) for row in design.get('initialOwnership', ())}
    events = sorted((track for track in design.get('tracks', ()) if track.get('action') == 'hold'),
                    key=lambda track: (track['end'], track.get('ownership') == 'transfer'))
    gaps = []
    event = 0
    ordered = sorted(shots, key=lambda row: row['end'])
    for index, shot in enumerate(ordered):
        while event < len(events) and events[event]['end'] <= shot['end'] + 1e-6:
            track = events[event]
            event += 1
            prop, actor = track.get('target'), track.get('subject')
            if track.get('ownership') == 'release':
                holders.discard((actor, prop))
            elif track.get('ownership') == 'transfer':
                if any(item == prop and owner != actor for owner, item in holders):
                    holders = {pair for pair in holders if pair[1] != prop}
                    holders.add((actor, prop))
            else:
                holders.add((actor, prop))
        for goal in (shot.get('continuity') or {}).get('heldAfter', ()):
            if non_owning_hand_action(goal.get('sourceQuote')):
                continue
            # A card-level outcome can be copied onto each of its camera beats.
            # Evaluate a repeated outcome at the end of its contiguous run.
            following = ordered[index + 1] if index + 1 < len(ordered) else {}
            if (shot.get('sourceCard') is not None and following.get('sourceCard') == shot['sourceCard']
                    and goal in (following.get('continuity') or {}).get('heldAfter', ())
                    and any(track.get('subject') == goal['owner'] and track.get('target') == goal['prop']
                            and track.get('ownership') != 'release' and shot['end'] <= track['start']
                            and track['end'] <= following['end'] for track in events[event:])):
                continue
            quote = goal['sourceQuote']
            planned_oral_hold = any(row['kind'] == 'oral_pickup' and row['subject'] == goal['owner']
                                    and row['target'] == goal['prop']
                                    and row['start'] < shot['end'] <= row['end'] + 1e-6
                                    for row in design.get('executionLinks', {}).get('requirements', ()))
            if quote and quote in source and (goal['owner'], goal['prop']) not in holders and not planned_oral_hold:
                gaps.append({'kind': 'source_possession_missing', 'status': 'mismatch',
                             'sourceCard': shot.get('sourceCard', 0), 'sourceQuote': quote,
                             'subject': goal['owner'], 'target': goal['prop'], 'action': 'hold',
                             'repairScope': 'source_design_coverage',
                             'message': '씬 종료 시 소지해야 할 물건이 해당 인물의 실행 동작에 연결되지 않았습니다.'})
    return gaps


def source_design_gaps(source, design):
    """Check explicit staging in the compiled plan before Blender is called."""
    from ..scenario.sections import mask_dialogue
    from .scene_execution_links import _mentions_entity
    from .scene_intent import _camera_source_lines, source_scene_sections
    from ..resources.scene_motion import linked_root_sample

    from .object_union import cross_card_handheld_uses, contextual_gaze_targets

    gaps = source_blocking_gaps(source, design) + _planned_possession_gaps(source, design)
    for label, uses in cross_card_handheld_uses(source).items():
        items = {obj['id'] for obj in design.get('subjects', ()) if obj.get('kind') == 'prop'
                 and _mentions_entity(label, obj)}
        for card, quote, _ in dict.fromkeys(uses):
            if not any(track.get('sourceCard') == card and
                       (track.get('target') in items or track.get('interactionTarget') in items
                        or track.get('subject') in items and track.get('action') != 'idle')
                       for track in design.get('tracks', ())):
                gaps.append({'kind': 'source_item_action_missing', 'status': 'mismatch',
                             'sourceCard': card, 'sourceQuote': quote, 'objectLabel': label,
                             'repairScope': 'source_design_coverage',
                             'message': f'{label}에 대한 요청 동작을 연결한 실행 트랙이 없습니다.'})
    for travel, gesture, requirement in source_stop_dependencies(source, design):
        if travel['end'] > gesture['start']:
            gaps.append({**requirement, 'kind': 'source_action_order_conflict', 'status': 'mismatch',
                         'repairScope': 'action_dependency', 'message': '이동이 끝나기 전에 후속 행동이 시작됩니다.'})
    people = [row for row in design.get('subjects', ()) if row.get('kind') == 'human']
    for card, section in enumerate(source_scene_sections(source)):
        shots = [row for row in design.get('scenes', ()) if row.get('sourceCard') == card]
        if not shots:
            continue
        text = section['text']
        body = mask_dialogue(text[len(section['heading']):])
        for clause in re.split(r'[.!?\n]', body):
            for label in contextual_gaze_targets(clause).values():
                targets = {obj['id'] for obj in design.get('subjects', ()) if obj.get('kind') == 'prop'
                           and _mentions_entity(label, obj)}
                if len(people) == 1 and not any(track.get('subject') == people[0]['id']
                        and track.get('sourceCard') == card and track.get('target') in targets
                        and (track.get('bodyPart') == 'head' or track.get('action') == 'turn')
                        for track in design.get('tracks', ())):
                    gaps.append({'kind': 'source_gaze_target_unconfirmed', 'status': 'unverified',
                                 'sourceCard': card, 'subject': people[0]['id'], 'sourceQuote': clause.strip(),
                                 'message': f'{label} 방향의 시선을 실행 트랙에서 확인할 수 없습니다.'})
        staging = _SOURCE_STAGING.split(text, maxsplit=1)
        camera_lines = _camera_source_lines(text) + (staging[1].splitlines() if len(staging) > 1 else [])
        for line in dict.fromkeys(camera_lines):
            if not re.search(r'교차\s*(?:편집|해서|하여|하며|해\s*보여)|\b(?:intercut|alternate\s+between)\b',
                             mask_dialogue(line), re.I) or _SOURCE_NEGATION.search(line):
                continue
            subjects = [row['id'] for row in people if _mentions_entity(line, row)]
            if len(subjects) < 2:
                continue
            singles = {focus[0] for shot in shots if len(focus := shot.get('camera', {}).get('focus', [])) == 1}
            if not set(subjects) <= singles:
                gaps.append({'kind': 'source_camera_sequence_missing', 'status': 'mismatch', 'sourceCard': card,
                             'repairScope': 'source_design_coverage',
                             'subjects': subjects, 'sourceQuote': line.strip(),
                             'message': '교차 촬영을 요청했으나 일부 인물의 개별 샷이 설계에 없습니다.'})
    passes = list(source_pass_by_requests(source, people))
    for track in design.get('tracks', ()):
        motion = track.get('motion') or {}
        if motion.get('mode') == 'pass_by' and not any(
                all(row[k] == track.get(k) for k in ('sourceCard', 'subject', 'target')) for row in passes):
            passes.append({**{key: track.get(key) for key in ('sourceCard', 'subject', 'target')},
                           'sourceQuote': motion.get('evidence') or ''})
    for row in passes:
        card, actor, target = row['sourceCard'], row['subject'], row['target']
        tracks = [t for t in design.get('tracks', ()) if t.get('subject') == actor and t.get('sourceCard') == card
                  and t.get('action') in ('walk', 'run', 'move')]
        def position(ident, time):
            return linked_root_sample(design, ident, time)['position']
        if not any(pass_by_crossed(position(actor, t['start']), position(target, t['start']),
                                   position(actor, t['end']), position(target, t['end'])) for t in tracks):
            gaps.append({'kind': 'source_pass_by_missing', 'status': 'mismatch',
                         'repairScope': 'source_design_coverage', **row,
                         'message': '상대 옆을 지나도록 요청했으나 이동 경로가 상대 위치 전후를 연결하지 않습니다.'})
    return gaps


def audit_source_evidence(source, design):
    """Conservative literal contradictions only; unresolved roles are never invented."""
    source=str(source or '')
    objects={s['id']:s for s in design.get('subjects',[])};issues=[];checks=[]
    from .scene_intent import source_scene_sections, source_timing_windows
    scenes = design.get('scenes', [])
    duration = max((scene['end'] for scene in scenes), default=0)
    windows = source_timing_windows(source_scene_sections(source), duration)
    for card, window in enumerate(windows):
        shots = [scene for scene in scenes if scene.get('sourceCard') == card]
        start, end = window['interval']
        actual = [[shot['start'], shot['end']] for shot in shots]
        matched = (actual and math.isclose(actual[0][0], start, abs_tol=1e-6)
                   and math.isclose(actual[-1][1], end, abs_tol=1e-6)
                   and all(math.isclose(left[1], right[0], abs_tol=1e-6) for left, right in zip(actual, actual[1:])))
        coverage_available = any('sourceCard' in scene for scene in scenes)
        row = {'kind': 'source_scene_timing', 'sourceCard': card, **window, 'actualIntervals': actual,
               'status': 'matched' if matched else 'mismatch' if coverage_available else 'unverified'}
        checks.append(row)
        if row['status'] == 'mismatch':
            issues.append(row)
    from .object_union import scoped_personal_props
    from .scene_execution_links import _is_clause_subject
    people = [obj for obj in objects.values() if obj.get('kind') == 'human']
    personal = scoped_personal_props(source, people)
    for key, quote in _mentions(source, include_unmodeled=True):
        found = [s for s in objects.values() if s.get('kind') == 'prop' and _object_type(s) == key]
        scoped = personal.get(key) or {}
        count = max(1, len(scoped.get('owners', [])))
        if len(found) < count:
            issues.append({'kind': 'required_object_missing', 'objectType': key, 'expectedCount': count,
                           'actualCount': len(found), 'sourceQuote': scoped.get('sourceQuote', quote)})
    sections = source_scene_sections(source)
    initial = sections[0]['text'] if sections else source
    for line in initial.splitlines():
        # Use only the noun immediately governed by the gaze verb. An
        # unresolved pronoun must never inherit an earlier action's object.
        for clause in re.split(r'[.!?;]', line):
            for match in re.finditer(r'([가-힣A-Za-z0-9_]+?)(?:을|를)\s*(?:함께\s*)?(?:바라|응시)', clause):
                nouns = _mentions(match[1], include_unmodeled=True)
                if not nouns:
                    continue
                expected = nouns[-1][0]
                for actor in people:
                    if not _is_clause_subject(clause[:match.start()], actor):
                        continue
                    target = (actor.get('initialState') or {}).get('facingTarget')
                    if target and _object_type(objects.get(target)) != expected:
                        issues.append({'kind': 'initial_gaze_conflicts_source', 'subject': actor['id'],
                                       'target': target, 'expectedObjectType': expected, 'sourceQuote': clause.strip()})
        spatial=re.search(r'(.+?)(뒤|앞)(?:에|에서).*(?:앉|서\s|배치|위치)',line)
        if spatial:
            nouns=_mentions(spatial[1],include_unmodeled=True)
            if nouns:
                key=nouns[-1][0];expected='behind' if spatial[2]=='뒤' else 'in_front_of'
                for rel in (design.get('spatialContext') or {}).get('relations',[]):
                    a,b=objects.get(rel.get('subject')),objects.get(rel.get('target'))
                    if a and b and _object_type(a)==key and b.get('kind')=='human' and rel['kind']==expected:
                        issues.append({'kind':'relation_conflicts_source','subject':b['id'],'target':a['id'],'expected':expected,'actualSubject':a['id'],'sourceQuote':line.strip()})
    vocabulary={k:v[0] for k,v in CATALOG.items()};vocabulary.update(REFERENCE_NOUNS)
    source_beat=None
    point_tracks=[t for t in design.get('tracks',[]) if t['action']=='point']
    for line in source.splitlines():
        heading=re.search(r'(?:장면|scene)\s*(\d+)',line,re.I)
        if heading:source_beat=int(heading[1])-1
        if not re.search(r'가리키|point',line,re.I):continue
        targets=[key for key,aliases in vocabulary.items() if any(re.search(re.escape(a)+r'(?:을|를)',line,re.I) for a in aliases)]
        tools=[key for key,aliases in vocabulary.items() if any(re.search(re.escape(a)+r'(?:으로|로)',line,re.I) for a in aliases)]
        if len(targets)!=1:continue
        for track in point_tracks:
            if source_beat is not None and track.get('sourceBeat')!=source_beat:continue
            if source_beat is None and len(point_tracks)>1:continue
            target=objects.get(track.get('target'))
            if _object_type(target)!=targets[0]:
                issues.append({'kind':'action_target_conflicts_source','subject':track['subject'],'actualTarget':track.get('target'),
                    'expectedObjectType':targets[0],'sourceQuote':line.strip(),'sourceBeat':track.get('sourceBeat')})
            for link in design.get('initialOwnership',[]):
                if link['owner']==track['subject'] and _object_type(objects.get(link['prop'])) in tools:
                    if (track.get('hand') or 'right')!=link['hand']:
                        issues.append({'kind':'tool_hand_conflicts_ownership','subject':track['subject'],'tool':link['prop'],'expectedHand':link['hand'],'actualHand':track.get('hand') or 'right'})
    unique=[];seen=set()
    for row in issues:
        key=repr(sorted((k,v) for k,v in row.items() if k!='sourceQuote'))
        if key not in seen:unique.append(row);seen.add(key)
    return {'status':'mismatch' if unique else 'unknown','issues':unique,'checks':checks,'evidence':'literal_source_and_execution_plan','semanticCompleteness':'unverified'}


def _measurement_number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _interval_coverage(times, start, end):
    """Check boundary and midpoint evidence without claiming every frame was checked."""
    first = math.ceil(start * 24 - 1e-6)
    last = math.ceil(end * 24 - 1e-6) - 1
    required = {first, (first + last) // 2, last}
    frames = {round(time * 24) for time in times}
    return last >= first and all(any(abs(frame - marker) <= 1 for frame in frames) for marker in required)


def _audit_interactions(plan, runtime, frames, record):
    kinds = {row['id']: row['kind'] for row in plan.get('subjects', [])}
    observations = {(r.get('subject'), r.get('target'), r.get('action'), r.get('start')): r
                    for r in runtime.get('propInteractions') or []}
    mechanisms = {'open_door', 'close_door', 'open_drawer', 'close_drawer', 'open_slide', 'close_slide',
                  'read_book', 'turn_page', 'close_book'}
    for track in plan.get('tracks', []):
        subject, target, action, start, end = (track.get(k) for k in ('subject','target','action','start','end'))
        facts = dict(subject=subject, target=target, action=action, start=start, end=end)
        result = observations.get((subject, target, action, start), {})
        if (action in PROP_ACTIONS or action in ('push','pull','press_pedal') and kinds.get(target)=='prop'
                or track.get('releaseTarget')):
            support = {}
            if track.get('releaseTarget'):
                result = observations.get((subject, target, 'place', start), {})
                support_rows = [row for row in (runtime.get('screenComposition', {}).get('contactValidation') or {}).get('checks', [])
                                if row.get('kind') == 'release_support' and row.get('subject') == target
                                and row.get('target') == track['releaseTarget']
                                and row.get('releaseTime', end) == end]
                if len(support_rows) == 1:
                    support = support_rows[0]
            measured, matched = result.get('samples', 0), result.get('matchedSamples', 0)
            measured, matched = support.get('measuredSamples', measured), support.get('contactSamples', matched)
            hand_samples = result.get('handSamples',measured)
            status = ('mismatch' if result.get('status') == 'mismatch' or matched < measured or support.get('status') == 'missing'
                      else 'matched' if result.get('status') == 'matched' and measured
                      and hand_samples==measured
                      and (not track.get('releaseTarget') or support.get('status') == 'observed')
                      else 'unverified')
            terminal = result.get('terminalMeasurement') or {}
            expected, observed = terminal.get('expected'), terminal.get('observed')
            has_terminal = _measurement_number(expected) and _measurement_number(observed)
            terminal_matches = has_terminal and abs(expected-observed) <= .02
            readable_completed = (action in ('read_book', 'turn_page', 'close_book') and result.get('heldReadable')
                                  and terminal_matches and measured and not result.get('reason')
                                  and (action == 'read_book' or result.get('changed')))
            hand_detail = bool(readable_completed and status != 'matched')
            record('prop_interaction', status, **facts, measuredSamples=measured, matchingSamples=matched,
                   maximumError=result.get('maximumError'), reason=result.get('reason'),
                   **({'handDetailDeferred': True, 'handSamples': hand_samples} if hand_detail else {}))
            if action in mechanisms:
                status = ('unverified' if not has_terminal
                          else 'matched' if terminal_matches and (result.get('status') == 'matched' or readable_completed)
                          else 'mismatch')
                record('prop_final_state', status, **facts, expected=expected, observed=observed,
                       measuredFrame=terminal.get('frame'))
        if action != 'hold' or not target or track.get('ownership') in ('transfer','release'):
            continue
        hand = track.get('hand') or 'right'
        rows = [row for row in frames if start <= row['time'] < end]
        measured = [(row['time'], max(distances)) for row in rows if (distances := [
            c['distance'] for obj in row['subjects'] if obj['id'] == subject
            for c in obj.get('contacts', []) if c.get('target') == target and c.get('hand') == hand
            and _measurement_number(c.get('distance'))])]
        # The approach can precede the grip. Once acquired, the requested hold must persist.
        acquired = next((time for time, error in measured if error <= .08), None)
        remaining = [(time, error) for time, error in measured if acquired is not None and time >= acquired]
        last_frame = math.ceil(end * 24 - 1e-6) - 1
        status = ('mismatch' if (measured and acquired is None) or any(error > .08 for _, error in remaining)
                  else 'matched' if acquired is not None and acquired <= (start + end) / 2
                  and len(remaining) == sum(row['time'] >= acquired for row in rows)
                  and len(remaining) >= 3 and round(remaining[-1][0] * 24) >= last_frame - 1
                  else 'unverified')
        record('hold_contact', status, **facts, hand=hand, acquiredAt=acquired,
               measuredSamples=len(remaining), coverage='sampled_frames_only')
    for contact in runtime.get('objectContacts') or []:
        distance = contact.get('distance')
        status = contact.get('status') if _measurement_number(distance) else 'unverified'
        record('object_contact', status if status in ('matched', 'mismatch') else 'unverified',
               **{key: contact.get(key) for key in ('subject','target','action','type','frame','distance','reason')})
    for interaction in runtime.get('characterInteractions') or []:
        status = interaction.get('status')
        if status == 'matched' and not interaction.get('measuredFrames'):
            status = 'unverified'
        record('character_contact', status if status in ('matched','mismatch') else 'unverified',
               **{key: interaction.get(key) for key in ('subject','target','action','start','end',
                   'measuredFrames','blockedFrames','mismatchFrames','maxError')})


def measured_rear_pullbacks(plan, runtime):
    """Measure the final keyed retreat and its change in projected subject size."""
    from statistics import median

    projection = runtime.get('screenComposition') or {}
    cameras = runtime.get('cameraSamples') or ()
    for index, shot in enumerate(plan.get('scenes', ())):
        policy = shot['camera'].get('directionPolicy') or {}
        if not policy.get('rearPullback') or len(shot['camera']['focus']) != 1:
            continue
        subject, = shot['camera']['focus']
        report = {'shot':index, 'subject':subject, 'start':shot['start'], 'end':shot['end'], 'status':'unverified'}
        phases = {row['frame']: row['rearPullback'] for row in cameras
                  if row.get('shot') == index and 'rearPullback' in row and not row.get('transitioning')
                  and not ({'Head', 'Torso'} & (row.get('foregroundBlockers') or {}).keys())}
        sizes = []
        if projection.get('source') == 'evaluated_blender_geometry':
            for frame in projection.get('samples', ()):
                if (phase := phases.get(frame['frame'])) is None:
                    continue
                entity = next((row for row in frame['subjects'] if row['id'] == subject), {})
                box = entity.get('bbox')
                angle = entity.get('travelAngle' if policy.get('followHeading') else 'bodyAngle')
                if box and entity.get('rendered') and entity.get('intersectsFrame') and isinstance(angle, (float, int)):
                    sizes.append((phase['phase'], box[3] - box[1], angle))
        opening = [height for phase, height, angle in sizes if phase <= .40]
        closing = [height for phase, height, angle in sizes if phase >= .85]
        if opening and closing:
            angle = min(row[2] for row in sizes)
            decrease = 1. - median(closing) / max(median(opening), .001)
            # Compare the final keyed camera with that frame's clear tracking
            # pose so a last-second occlusion correction cannot fake retreat.
            tail = [row['distance'] - row['baseDistance'] for row in phases.values() if row['phase'] >= .85]
            retreat = median(tail) if tail else 0.
            report.update(projectedHeightDecrease=round(decrease, 4), retreatMetres=round(retreat, 4),
                          minimumRearAngle=round(angle, 2), openingSamples=len(opening), closingSamples=len(closing),
                          status='matched' if decrease >= .15 and retreat >= .05 and angle >= 145 else 'mismatch')
        yield report


def audit_execution_measurements(plan, runtime, *, direction=None, source=''):
    frames=(runtime.get('screenComposition') or {}).get('samples') or [];checks=[];issues=[]
    def record(kind,status,**facts):
        row={'kind':kind,'status':status,**facts};checks.append(row)
        if status!='matched':issues.append(row)
    from .scene_measurement_requirements import audit_measurement_requirements
    for row in audit_measurement_requirements(plan, frames, direction, source):
        record('source_measurement', **row)
    _audit_interactions(plan, runtime, frames, record)
    for pullback in measured_rear_pullbacks(plan, runtime):
        record('rear_pullback', **pullback)
    for subject in plan.get('subjects',[]):
        if not any(s.get('id')==subject['id'] and s.get('worldPosition') is not None for row in frames for s in row['subjects']):
            record('required_measurement_missing','unverified',subject=subject['id'],field='worldPosition')
    mouth_preview_disabled = runtime.get('mouthPreviewEnabled') is False
    if not mouth_preview_disabled and any(t['action']=='speak' for t in plan.get('tracks',[])):
        last_frame=round(max((shot['end'] for shot in plan.get('scenes',[])),default=0)*24)
        for subject in plan.get('subjects',[]):
            if subject['kind']!='human':
                continue
            ident=subject['id']
            tracks=[t for t in plan['tracks'] if t['subject']==ident and t['action']=='speak']
            observed={row.get('frame',round(row['time']*24)+1):obj for row in frames
                      for obj in row['subjects'] if obj['id']==ident}
            missing=0
            mismatches=0
            offscreen=0
            measured=0
            for frame,obj in observed.items():
                time=(frame-1)/24
                expected=any(t['start']<=time<t['end'] for t in tracks)
                aperture=obj.get('mouthOpening')
                if type(aperture) not in (float,int) or not math.isfinite(aperture):
                    missing+=1
                    continue
                measured+=1
                mismatches+=bool(aperture>.002)!=expected
                offscreen+=expected and obj.get('intersectsFrame') is False
            if tracks:
                expected_frames={math.ceil(t[key]*24-1e-9)+1 for t in tracks for key in ('start','end')}
                missing+=sum(frame not in observed for frame in expected_frames if 1<=frame<=last_frame)
            record('previs_mouth_motion','mismatch' if mismatches else 'unverified' if missing or not measured else 'matched',
                   subject=ident,measuredSamples=measured,mismatchSamples=mismatches,missingSamples=missing,
                   offscreenSpeakingSamples=offscreen, evidence='evaluated_blender_mouth_aperture')
    from ..resources.scene_motion import camera_transition
    for index, shot in enumerate(plan.get('scenes', [])):
        policy = shot['camera'].get('directionPolicy') or {}
        if policy.get('reference') != 'subject' or policy.get('view') != 'front' or not policy.get('requireFacing', True):
            continue
        body_front = policy.get('frontAnchor') == 'body'
        field, kind, limit = ('bodyAngle', 'body_direction', 30) if body_front else ('faceAngle', 'face_direction', 70)
        settled = [row for row in frames if shot['start'] <= row['time'] < shot['end'] and
                   camera_transition(index, row['time'] - shot['start'], shot['end'] - shot['start'],
                                     shot['camera'].get('transition', 'continuous'))[1] >= 1]
        for ident in shot['camera']['focus']:
            values = [s for row in settled for s in row['subjects'] if s['id'] == ident]
            angles=[s[field] for s in values if _measurement_number(s.get(field))]
            record(kind if angles else 'required_measurement_missing',
                   'unverified' if len(angles)!=len(values) or not angles else 'matched' if max(angles)<=limit else 'mismatch',
                   subject=ident,start=shot['start'],end=shot['end'],maximumAngle=max(angles,default=None), limit=limit, field=field)
    root_anchors = {}
    for anchor in runtime.get('rootContinuity', ()):
        key = (anchor['subject'], anchor['start'], anchor['end'])
        root_anchors.setdefault(key, []).append(anchor)
    for track_index, track in enumerate(plan.get('tracks',[])):
        values=[(row,s) for row in frames if track['start']<=row['time']<track['end'] for s in row['subjects'] if s['id']==track['subject']]
        if (track.get('motion') or {}).get('mode') == 'drop':
            ordered = sorted(values, key=lambda item: item[0]['time'])
            heights = [obj['worldPosition'][2] for _, obj in ordered
                       if isinstance(obj.get('worldPosition'), (list, tuple))
                       and len(obj['worldPosition']) == 3 and _measurement_number(obj['worldPosition'][2])]
            rise = max((end - start for start, end in zip(heights, heights[1:])), default=0.)
            descent = heights[0] - heights[-1] if heights else 0.
            status = ('unverified' if len(heights) < 2 else
                      'mismatch' if rise > .005 or descent <= .005 else 'matched')
            record('gravity_drop_direction', status, subject=track['subject'], target=track.get('target'),
                   start=track['start'], end=track['end'], measuredSamples=len(heights),
                   maximumRise=round(rise, 5), verticalDescent=round(descent, 5))
            continue
        if (track.get('motion') or {}).get('mode') == 'pass_by':
            actor, target = track['subject'], track['target']
            paired = []
            for frame in frames:
                poses = {row['id']: row.get('worldPosition') for row in frame['subjects']
                         if row['id'] in (actor, target)}
                if all(isinstance(poses.get(key), (list, tuple)) and len(poses[key]) == 3
                       and all(_measurement_number(value) for value in poses[key]) for key in (actor, target)):
                    paired.append((frame['time'], poses[actor], poses[target]))
            tolerance = 1/24 + 1e-6
            opening = [row for row in paired if abs(row[0] - track['start']) <= tolerance]
            ending = [row for row in paired if abs(row[0] - track['end']) <= tolerance]
            status = 'unverified'
            if opening and ending:
                first = min(opening, key=lambda row: abs(row[0] - track['start']))
                last = min(ending, key=lambda row: abs(row[0] - track['end']))
                if first[0] < last[0]:
                    status = 'matched' if pass_by_crossed(*first[1:], *last[1:]) else 'mismatch'
            record('pass_by_execution', status, subject=actor, target=target,
                   start=track['start'], end=track['end'], evidence='evaluated_blender_root_positions')
        if track['action'] == 'speak':
            observed = [obj['state'] for _, obj in values if isinstance(obj.get('state'), dict)]
            state_field = 'vocal_action' if track.get('channel') == 'vocal' else 'action'
            matches = sum(state.get(state_field) == 'speak' for state in observed)
            status = ('mismatch' if matches < len(observed)
                      else 'unverified' if not values or len(observed) < len(values)
                      else 'matched')
            record('vocal_execution', status, subject=track['subject'], sourceCard=track.get('sourceCard'),
                   start=track['start'], end=track['end'], matchingSamples=matches, samples=len(values))
        if not values and track['action']!='idle':
            record('required_measurement_missing','unverified',subject=track['subject'],action=track['action'],sourceBeat=track.get('sourceBeat'))
        if values and track['action']!='idle':
            errors=[];yaw_errors=[]
            kind=next(s['kind'] for s in plan['subjects'] if s['id']==track['subject'])
            for row,obj in values:
                state=sample_track(plan,track['subject'],row['time']);position=obj.get('worldPosition')
                if not position:continue
                desired=list(state['position'])
                if kind=='human':
                    pose=human_pose(state);desired[2]+=pose['jump']+.1*pose['fall']
                interval = state.get('rootMotion')
                if interval:
                    anchors = root_anchors.get((track['subject'], *interval), ())
                    anchor = next((item for item in reversed(anchors) if item['firstFrameTime'] <= row['time']), None)
                    if anchor:
                        first = anchor['firstFrameTime']
                        progress = min(1., (row['time'] - first) / max(1 / 24, anchor['end'] - first - 1 / 24))
                        desired = rebase_motion_position(desired, anchor['plannedStart'], anchor['executedStart'], progress)
                errors.append(math.dist(position,desired))
                camera_facing=any(t['subject']==track['subject'] and t.get('faceCamera')
                    and t['action']=='turn' and t.get('bodyPart')!='head'
                    and t['start']<=row['time']<t['end'] for t in plan.get('tracks',[]))
                if obj.get('worldYaw') is not None and not camera_facing:
                    yaw_errors.append(abs((obj['worldYaw']-state['yaw']+180)%360-180))
            record('root_execution','unverified' if len(errors)!=len(values) else 'matched' if max(errors)<=.03 else 'mismatch',
                   subject=track['subject'],action=track['action'],sourceBeat=track.get('sourceBeat'),maximumPositionError=max(errors,default=None))
            if yaw_errors:record('root_direction','matched' if max(yaw_errors)<=3 else 'mismatch',subject=track['subject'],maximumError=max(yaw_errors))
        if track['action'] == 'bow':
            angles = []
            for row, obj in values:
                joints = obj.get('joints') or {}
                head, pelvis = joints.get('Head'), joints.get('Pelvis')
                if all(isinstance(point, (list, tuple)) and len(point) == 3
                       and all(_measurement_number(value) for value in point) for point in (head, pelvis)):
                    dx, dy, dz = (a - b for a, b in zip(head, pelvis))
                    angles.append(math.degrees(math.atan2(math.hypot(dx, dy), dz)))
            kneeling = any((obj.get('state') or {}).get('posture') == 'kneel' for _, obj in values)
            minimum = 40 if kneeling else 12
            peak = max(angles, default=None)
            record('bow_pose_execution', 'unverified' if peak is None else 'matched' if peak >= minimum else 'mismatch',
                   track=track_index, subject=track['subject'], sourceBeat=track.get('sourceBeat'), action='bow',
                   maximumInclination=peak, minimumInclination=minimum, measuredSamples=len(angles))
        if track['action'] == 'stand_up':
            from .scene_state import _measure_source_flow_state

            result = _measure_source_flow_state(plan, track, track['subject'], ('upright', None, None), frames)
            record('upright_pose_execution', result['status'], track=track_index, subject=track['subject'],
                   sourceBeat=track.get('sourceBeat'), action=track['action'],
                   **{key: value for key, value in result.items() if key not in ('status', 'target')})
        if (track['action'] == 'turn' and track.get('bodyPart') != 'head'
                and track.get('target') not in (None, 'camera') and not track.get('faceCamera')):
            errors = []
            minimum_time = track['end'] - max(2 / 24, .15 * (track['end'] - track['start']))
            settled = [(row, obj) for row, obj in values if row['time'] >= minimum_time]
            for row, obj in settled:
                target = next((item for item in row['subjects'] if item['id'] == track['target']), {})
                a, b = obj.get('worldPosition'), target.get('worldPosition')
                yaw = obj.get('worldYaw')
                if a and b and _measurement_number(yaw) and math.dist(a[:2], b[:2]) > .05:
                    desired = face_camera_yaw(a, b, yaw)
                    errors.append(abs((yaw - desired + 180) % 360 - 180))
            record('targeted_body_turn', 'unverified' if not errors or len(errors) != len(settled)
                   else 'matched' if max(errors) <= 12 else 'mismatch',
                   subject=track['subject'], target=track['target'], track=track_index,
                   maximumError=max(errors, default=None), measuredSamples=len(errors))
        if track['action'] == 'lower_arms':
            sides = ('L_Hand',) if track.get('hand') == 'left' else ('R_Hand',) if track.get('hand') == 'right' else ('L_Hand', 'R_Hand')
            heights = []
            for _, obj in values:
                joints = obj.get('joints') or {}
                if all(name in joints for name in (*sides, 'Torso')):
                    heights.append([joints[name][2] - joints['Torso'][2] for name in sides])
            opening = [max(row[i] for row in heights[:3]) for i in range(len(sides))] if len(heights) >= 6 else []
            ending = [max(row[i] for row in heights[-3:]) for i in range(len(sides))] if opening else []
            drops = [a - b for a, b in zip(opening, ending)]
            record('lowered_hands_trajectory', 'unverified' if not drops
                   else 'matched' if all(drop >= .04 and final <= -.12 for drop, final in zip(drops, ending))
                   else 'mismatch', subject=track['subject'], target=track.get('target'), track=track_index,
                   measuredSamples=len(heights), verticalDrops=drops)
        if track.get('faceCamera') and track['action']=='turn' and track.get('bodyPart')!='head':
            # Check the settled end of the requested turn, including inherited
            # head orientation. A concurrent speech/gesture track is not a
            # competing demand to restore the old absolute body yaw.
            fraction = track.get('faceCameraTurnFraction')
            settled=[(row,obj) for row,obj in values if row['time']>=track['start']
                     + (fraction if fraction is not None else .9)*(track['end']-track['start'])]
            explicit_head=any(t['subject']==track['subject'] and t.get('bodyPart')=='head' and t.get('target')
                and t['start']<track['end'] and t['end']>track['start'] for t in plan.get('tracks',[]))
            if fraction is not None or not explicit_head:
                angles = []
                for row, obj in settled:
                    if fraction is None:
                        if _measurement_number(obj.get('faceAngle')):
                            angles.append(obj['faceAngle'])
                        continue
                    yaw = obj.get('worldYaw')
                    position = obj.get('worldPosition')
                    camera_position = (row.get('camera') or {}).get('position')
                    if _measurement_number(yaw) and position and camera_position:
                        target = face_camera_yaw(position, camera_position, yaw)
                        angles.append(abs((target-yaw+180)%360-180))
                record('camera_facing','unverified' if not settled or len(angles)!=len(settled)
                    else 'matched' if max(angles)<=25 else 'mismatch',subject=track['subject'],
                    maximumAngle=max(angles,default=None),measuredSamples=len(angles))
        if (track.get('target') is not None and scene_is_gaze(track)
                and track.get('bodyPart')!='body' and track['action']!='avert_gaze'
                and (track['action'] not in ('head_up', 'head_down', 'head_tilt')
                     or track.get('tracking') in ('once', 'continuous'))
                and (track['target']=='camera' or any(obj.get('gazeMeasurement') for _,obj in values))):
            settle=(min(.35,track['end']-track['start']) if track.get('tracking')=='continuous'
                    else max(0.,track['end']-track['start']-1/24))
            observations=[obj for row,obj in values if row['time']>=track['start']+settle-1e-6]
            measured=[obj.get('gazeMeasurement',{}) for obj in observations]
            errors=[row['errorDegrees'] for row in measured if row.get('target')==track['target']
                    and type(row.get('errorDegrees')) in (int,float)]
            record('tracking_direction' if errors else 'required_measurement_missing',
                   'unverified' if not observations or len(errors)!=len(observations)
                   else 'matched' if max(errors)<=12 else 'mismatch',
                   subject=track['subject'],target=track['target'],tracking=track.get('tracking'),
                   track=track_index,bodyPart=track.get('bodyPart'),maximumError=max(errors,default=None))
        elif track.get('tracking') in ('once','continuous') and track.get('target') not in (None,'camera') and values:
            comparisons=[]
            observations=values if track['tracking']=='continuous' else values[-1:]
            for row,obj in observations:
                if track['tracking']=='continuous' and row['time']<track['start']+.35:continue
                anchor=row if track['tracking']=='continuous' else values[0][0]
                objects={s['id']:s for s in anchor['subjects']};a=objects.get(track['subject'],{});b=objects.get(track['target'],{})
                origin=a.get('worldPosition');target=b.get('worldPosition')
                yaw=obj.get('worldYaw') if track.get('bodyPart')=='body' else obj.get('headWorldYaw')
                if origin is None or target is None or yaw is None:continue
                desired=face_camera_yaw(origin,target,yaw)
                comparisons.append(abs((yaw-desired+180)%360-180))
            record('tracking_direction' if comparisons else 'required_measurement_missing',
                   'unverified' if not comparisons else 'matched' if max(comparisons)<=12 else 'mismatch',
                   subject=track['subject'],target=track['target'],tracking=track['tracking'],
                   track=track_index,bodyPart=track.get('bodyPart'),maximumError=max(comparisons,default=None))
        if track['action']=='point':
            rows=[r for r in (runtime.get('pointingDiagnostics') or {}).get(track['subject'],[]) if track['start']<=((r['frame']-1)/24)<track['end']]
            expected='L' if track.get('hand')=='left' else 'R'
            record('executed_hand' if rows else 'required_measurement_missing','unverified' if not rows else 'matched' if all(r['side']==expected for r in rows) else 'mismatch',
                   subject=track['subject'],expectedHand=expected,actualHands=sorted({r['side'] for r in rows}))
    grip_events = runtime.get('propGripDiagnostics') or []
    for link in plan.get('initialOwnership',[]):
        measured_end = next((event['time'] for event in grip_events
            if event.get('prop') == link['prop'] and _measurement_number(event.get('time'))
            and link['owner'] in event.get('before', []) and link['owner'] not in event.get('after', [])
            and event.get('evidence') == 'measured_hand_contact'), None)
        releases=[t['end'] if t.get('releaseTarget') else t['start'] for t in plan.get('tracks',[]) if (t.get('target')==link['prop'] and t.get('ownership')=='release')
                  or (t['subject']==link['prop'] and t['action'] in ('fly','fall','move'))]
        releases.extend(t['start'] for t in plan.get('tracks',[]) if t.get('target')==link['prop']
            and t.get('ownership')=='transfer' and t['subject']!=link['owner'])
        until = measured_end if measured_end is not None else min(releases,default=float('inf'))
        values=[s for row in frames if row['time']<until-1e-6 for s in row['subjects'] if s['id']==link['prop']]
        observed=[s for s in values if isinstance(s.get('ownership'),list)]
        record('ownership' if observed else 'required_measurement_missing','unverified' if len(observed)!=len(values) or not values else
               'matched' if all(link['owner'] in s['ownership'] for s in observed) else 'mismatch',
               subject=link['prop'],owner=link['owner'],hand=link['hand'],measuredSamples=len(observed))
    for transfer_index, transfer in enumerate(plan.get('tracks', ())):
        if transfer.get('ownership') != 'transfer':
            continue
        changes=[t['end'] if t.get('releaseTarget') else t['start'] for t in plan.get('tracks',[]) if t is not transfer
            and t.get('target')==transfer.get('target') and t.get('ownership') in ('transfer','release')
            and t['start']>=transfer['end']]
        changes.extend(t['start'] for t in plan.get('tracks',[]) if t['subject']==transfer['target']
                       and t['action'] in ('move','fly','fall') and t['start']>=transfer['end'])
        until=min(changes,default=float('inf'))
        # An observed final-frame placement may stand for the half-open endpoint.
        placed = [event['time'] for event in grip_events if event.get('prop') == transfer['target']
                  and set(event.get('before', [])) == {transfer['subject']} and not event.get('after')
                  and event.get('placementReleaseTime') == until and event.get('evidence') == 'measured_hand_contact'
                  and _measurement_number(event.get('time')) and until-1/24-1e-6 <= event['time'] <= until]
        if placed:
            until = min(placed) - 1e-6
        # Final keyed frame can precede the authored endpoint by one 24fps frame.
        values=[s for row in frames if transfer['end']-1/24-1e-6<=row['time']<until
            for s in row['subjects'] if s['id']==transfer['target']]
        observed=[s for s in values if isinstance(s.get('ownership'),list)]
        status=('unverified' if not values or len(observed)!=len(values) else
            'matched' if all(set(s['ownership'])=={transfer['subject']} for s in observed) else 'mismatch')
        record('ownership_transfer',status,track=transfer_index,subject=transfer['target'],owner=transfer['subject'],
            hand=transfer.get('hand') or 'right',start=transfer['start'],end=transfer['end'],measuredSamples=len(observed))
        receiver=transfer['subject'];prop=transfer['target'];start=transfer['start'];end=transfer['end']
        changes=[event for event in runtime.get('propGripDiagnostics') or []
                 if event.get('prop')==prop and _measurement_number(event.get('time'))
                 and start-1e-6<=event['time']<end+1e-6 and receiver in event.get('after', [])
                 and receiver not in event.get('before', [])]
        event=changes[0] if len(changes)==1 else {}
        donors=event.get('before', []); when=event.get('time')
        facts=dict(track=transfer_index, subject=prop, owner=receiver, start=start, end=end, changedAt=when)
        prior=[s['ownership'] for row in frames if when is not None and row['time']<when-1e-6
               for s in row['subjects'] if s['id']==prop and isinstance(s.get('ownership'),list)]
        pre_status=('unverified' if not event else 'mismatch' if len(donors)!=1 else
                    'unverified' if not prior else 'matched' if set(prior[-1])==set(donors) else 'mismatch')
        record('transfer_previous_owner',pre_status,**facts,previousOwners=donors)
        change_status=('mismatch' if len(changes)>1 or event and set(event['after'])!={receiver}
                       else 'matched' if event else 'unverified')
        record('transfer_transition',change_status,**facts)
        distances=event.get('contactDistances') or {}
        required=[distances.get(owner) for owner in [*donors, receiver]]
        contact_status=('unverified' if len(donors)!=1 or event.get('evidence')!='measured_hand_contact'
                        or not all(map(_measurement_number,required))
                        else 'matched' if max(required)<=.08 else 'mismatch')
        record('transfer_contact',contact_status,**facts,distances=distances)
        if event:
            next_change = min((row['time'] for row in runtime.get('propGripDiagnostics') or []
                if row.get('prop')==prop and _measurement_number(row.get('time'))
                and row['time']>when and receiver in row.get('before',[]) and receiver not in row.get('after',[])),
                default=float('inf'))
            horizon=min(until,max((shot['end'] for shot in plan.get('scenes',[])),default=end))
            ongoing=[(row['time'],s.get('ownership')) for row in frames if when<row['time']<horizon
                     for s in row['subjects'] if s['id']==prop]
            maintained=('mismatch' if next_change<horizon or any(isinstance(owners,list) and set(owners)!={receiver}
                        for _,owners in ongoing) else 'matched' if ongoing
                        and all(isinstance(owners,list) for _,owners in ongoing)
                        and max(ongoing[-1][0], min(placed, default=0))>=horizon-2/24-1e-6 else 'unverified')
            record('transfer_ownership_maintenance',maintained,**facts,until=horizon,measuredSamples=len(ongoing))
        else:
            record('transfer_ownership_maintenance','unverified',**facts,measuredSamples=0)
    execution_links=plan.get('executionLinks') or {}
    for link in execution_links.get('attachments',[]):
        errors=[];seat_errors=[];tested=0
        for row in frames:
            if not link['start']<=row['time']<link['end']:continue
            tested+=1;objects={s['id']:s for s in row['subjects']};child=objects.get(link['subject'],{});parent=objects.get(link['parent'],{})
            if child.get('worldPosition') is None or parent.get('worldPosition') is None or parent.get('worldYaw') is None:continue
            from ..resources.scene_motion import _scene_rotate_xy
            expected=[a+b for a,b in zip(parent['worldPosition'],_scene_rotate_xy(link['offset'],parent['worldYaw']))]
            errors.append(math.dist(child['worldPosition'],expected))
            seat=(parent.get('anchors') or {}).get('seat')
            contact=child.get('postureContact')
            if link.get('anchor')=='seat' and seat and contact:
                seat_errors.append(math.dist(seat,contact))
        record('parent_motion','unverified' if len(errors)!=tested or not tested else 'matched' if max(errors)<=.03 else 'mismatch',subject=link['subject'],target=link['parent'],maximumError=max(errors,default=None))
        if link.get('anchor')=='seat':
            record('seat_contact','unverified' if len(seat_errors)!=tested or not tested
                   else 'matched' if max(seat_errors)<=.05 else 'mismatch',
                   subject=link['subject'],target=link['parent'],maximumError=max(seat_errors,default=None))
    for contact in execution_links.get('contacts',[]):
        tested=0;errors=[];times=[]
        for row in frames:
            if not contact['start']<=row['time']<contact['end']:continue
            tested+=1;actor=next((s for s in row['subjects'] if s['id']==contact['subject']),{})
            values=[c['distance'] for c in actor.get('anchorContacts',[]) if c['target']==contact['target'] and c['hand']==contact['hand'] and c['anchor']==contact['anchor'] and _measurement_number(c.get('distance'))]
            if values:
                errors.append(max(values));times.append(row['time'])
        status=('mismatch' if any(error>contact['tolerance'] for error in errors)
                else 'matched' if len(errors)==tested and _interval_coverage(times,contact['start'],contact['end'])
                else 'unverified')
        record('sustained_contact',status,subject=contact['subject'],target=contact['target'],hand=contact['hand'],
               start=contact['start'],end=contact['end'],maximumError=max(errors,default=None),
               measuredSamples=len(errors),sampledFrames=tested,coverage='sampled_frames_only')
    for requirement in execution_links.get('requirements',[]):
        if requirement['kind'].startswith('unsupported_'):
            record('execution_unsupported','unsupported',subject=requirement['subject'],target=requirement['target'],reason=requirement['kind'])
        if requirement['kind']=='collision_free':
            values=[v for row in frames if requirement['start']<=row['time']<requirement['end'] for v in row.get('collisions',[]) if v['subject']==requirement['subject'] and v['target']==requirement['target']]
            status='unverified' if not values or any(v['classification']=='aabb_overlap_only' for v in values) else 'matched'
            if any(v['classification']=='surface_intersection' for v in values):status='mismatch'
            record('collision_free',status,subject=requirement['subject'],target=requirement['target'],surfaceIntersections=sum(v['classification']=='surface_intersection' for v in values),overlapOnly=sum(v['classification']=='aabb_overlap_only' for v in values))
        if requirement['kind']=='preparation':
            values=[s for row in frames if requirement['start']<=row['time']<requirement['end'] for s in row['subjects'] if s['id']==requirement['subject']]
            speech=any(s.get('state',{}).get('vocal_action')=='speak' for s in values)
            record('preparation_before_speech','unverified' if not values else 'mismatch' if speech else 'matched',subject=requirement['subject'])
        if requirement['kind']=='tail_wag':
            values=[s.get('partRotations',{}).get('tail') for row in frames if requirement['start']<=row['time']<requirement['end'] for s in row['subjects'] if s['id']==requirement['subject']]
            values=[v[2] for v in values if v is not None]
            record('tail_motion','unverified' if len(values)<2 else 'matched' if max(values)-min(values)>.03 else 'mismatch',subject=requirement['subject'])
        if requirement['kind']=='motion_distance_shortfall':
            values=[s['worldPosition'] for row in frames if requirement['start']<=row['time']<=requirement['end'] for s in row['subjects'] if s['id']==requirement['subject'] and s.get('worldPosition')]
            observed=math.dist(values[0],values[-1]) if len(values)>=2 else None
            record('requested_motion_distance','unverified' if observed is None else 'matched' if observed>=requirement['expectedDistance']*.95 else 'mismatch',subject=requirement['subject'],expectedDistance=requirement['expectedDistance'],measuredDistance=observed)
        if requirement['kind']=='ground':
            errors=[abs(s['meshBounds']['min'][2]-row['groundHeight']) for row in frames if requirement['start']<=row['time']<requirement['end'] and row.get('groundHeight') is not None for s in row['subjects'] if s['id']==requirement['subject'] and s.get('meshBounds')]
            record('ground_contact','unverified' if not errors else 'matched' if max(errors)<.03 else 'mismatch',subject=requirement['subject'],maximumError=max(errors,default=None))
        if requirement['kind']=='after_stop':
            values=[s['worldPosition'] for row in frames if requirement['start']<=row['time']<requirement['end'] for s in row['subjects'] if s['id']==requirement['target'] and s.get('worldPosition')]
            motion=[t for t in plan['tracks'] if t['subject']==requirement['target'] and t['action'] in ('move','walk','run','fly') and t['start']<requirement['end'] and t['end']>requirement['start']]
            error=max((math.dist(values[0],v) for v in values),default=None)
            record('action_after_stop','unverified' if len(values)<2 else 'mismatch' if motion or error>.03 else 'matched',subject=requirement['subject'],target=requirement['target'])
        if requirement['kind']=='stop':
            values=[s['worldPosition'] for row in frames if requirement['start']<=row['time']<requirement['end'] for s in row['subjects'] if s['id']==requirement['subject'] and s.get('worldPosition') is not None]
            error=max((math.dist(values[0],v) for v in values),default=None)
            record('stop_after_movement','unverified' if len(values)<2 else 'matched' if error<=.03 else 'mismatch',subject=requirement['subject'],maximumError=error)
    for shot in plan['scenes']:
        interior=shot['camera'].get('interior')
        if not interior:continue
        errors=[];tested=0
        for row in frames:
            if not shot['start']<=row['time']<shot['end']:continue
            tested+=1;parent=next((s for s in row['subjects'] if s['id']==interior['parent']),{})
            anchor=(parent.get('anchors') or {}).get(interior['anchor']);camera=(row.get('camera') or {}).get('position')
            if anchor and camera:errors.append(math.dist(anchor,camera))
        record('interior_camera','unverified' if len(errors)!=tested or not tested else 'matched' if max(errors)<=.03 else 'mismatch',subject=interior['parent'],maximumError=max(errors,default=None))
    from .scene_state import validate_scene_flow_measurements
    flow=validate_scene_flow_measurements(plan,runtime,source=source)
    for check in flow['checks']:
        record('scene_flow_endpoint', check['status'], **{k:v for k,v in check.items() if k!='status'})
    for issue in flow['issues']:
        if issue not in flow['checks']:
            record('scene_flow_unresolved',issue['status'],**{k:v for k,v in issue.items() if k!='status'})
    return {'passed':not issues,'status':'unverified' if issues and all(i['status']=='unverified' for i in issues) else 'mismatch' if issues else 'sampled',
            'checks':checks,'issues':issues,'evidence':'evaluated_blender_measurements',
            **({'mouthMotion':'not_assessed'} if mouth_preview_disabled else {})}
