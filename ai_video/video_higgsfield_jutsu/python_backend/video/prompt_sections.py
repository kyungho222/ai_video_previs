"""Pure model-input section normalization; execution/source data are never changed."""
from collections import Counter
from copy import deepcopy
from itertools import groupby
import json
import re

from .seedance_assembly import (
    SEEDANCE_PROFILES,
    assemble_seedance_sections,
    seedance_sections as seedance_sections,
    seedance_final_sections as seedance_final_sections,
)


WAN_OPENING_TEXT_REVISION = 7
_PROMPT_ASSEMBLERS = dict.fromkeys(SEEDANCE_PROFILES, assemble_seedance_sections)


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



_SUBMISSION_SECTIONS = re.compile(
    r'(?m)^(?P<name>REFERENCES|VOICE DIALOGUE|PERFORMANCE NOTES|PREVIS CORRECTIONS[^\n]*|'
    r'CAST ASSETS|APPEARANCE TIMELINE|OPENING|KEY ACTIONS|CAMERA|SCENE FLOW|'
    r'STATE CONTINUITY|USER CONTEXT|COMMON POLICIES|CLIP AUDIO|SCREEN PRESENCE|IN-SCENE TEXT|'
    r'VISUAL COMPLETION FROM THE USER REQUEST|DELEGATED DETAILS|UNRESOLVED CONFLICTS)\n'
)


def _remove_redundant_speech_actions(body, windows):
    try:
        actions = json.loads(body)
    except ValueError:
        return body, 0

    def redundant(row):
        return (isinstance(row, dict)
                and set(row) <= {'action', 'channel', 'evidence', 'languageOverride',
                                 'object', 'performance', 'time'}
                and row.get('action') == 'speak' and row.get('channel') == 'vocal'
                and row.get('performance', 'speech') == 'speech'
                and any(row.get('object') == actor and row.get('time') == [start, end]
                        and row.get('languageOverride') in (None, language)
                        for actor, start, end, language in windows))

    removed = 0
    if isinstance(actions, list):
        kept = [row for row in actions if not redundant(row)]
        removed = len(actions) - len(kept)
        actions = kept
    elif isinstance(actions, dict) and isinstance(actions.get('groups'), list):
        groups = []
        for group in actions['groups']:
            if (not isinstance(group, dict) or set(group) != {'defaults', 'records'}
                    or not isinstance(group['defaults'], dict) or not isinstance(group['records'], list)):
                groups.append(group)
                continue
            records = [row for row in group['records'] if not isinstance(row, dict)
                       or not redundant({**group['defaults'], **row})]
            removed += len(group['records']) - len(records)
            if records or not group['records']:
                groups.append({**group, 'records': records})
        actions['groups'] = groups
    if not removed:
        return body, 0
    return json.dumps(actions, ensure_ascii=False, separators=(',', ':')) + body[len(body.rstrip()):], removed


def _share_scene_background(context):
    """Lift a setting into common scope only when every scene declares it identically."""
    lines = context.splitlines(keepends=True)
    heading = re.compile(r'^\s*(?:#{1,3}\s*)?(?:씬|장면)\s*(\d+)[.\s:]')
    scenes = [(index, int(match[1])) for index, line in enumerate(lines)
              if (match := heading.match(line))]
    if len(scenes) < 2 or [number for _, number in scenes] != list(range(1, len(scenes) + 1)):
        return context, 0
    settings = []
    for offset, (start, _) in enumerate(scenes):
        end = scenes[offset + 1][0] if offset + 1 < len(scenes) else len(lines)
        content = lines[start + 1:end]
        if any(line.lstrip().startswith('#') or line.strip() in ('---', 'LATEST USER REQUEST')
               for line in content):
            return context, 0
        matches = [(start + 1 + i, line.strip()) for i, line in enumerate(content)
                   if re.match(r'^\s*[-*]\s*배경\s*[:：]\s*\S', line)]
        if len(matches) != 1:
            return context, 0
        settings.extend(matches)
    if len({line for _, line in settings}) != 1:
        return context, 0
    removed = {i for i, _ in settings}
    combined = [line for i, line in enumerate(lines) if i not in removed]
    combined.insert(scenes[0][0], '모든 씬의 공통 설정\n' + settings[0][1] + '\n\n')
    # Preserve section separation even when the last deleted line ended the block.
    return ''.join(combined).rstrip() + context[len(context.rstrip()):], len(settings) - 1


_HAILUO_CAMERA_POLICY = re.compile(
    r'^(Scene plan \d+, [\d.]+–[\d.]+s camera focus=.+) directionPolicy='
    r'\{"reference":"(subject|group)","view":"front","allowOcclusion":false,"requireFacing":false\}$'
)


_HAILUO_LIVE_ACTION_STYLE = (
    "Natural photorealistic live-action appearance. Use soft, balanced lighting and moderate contrast. "
    "Preserve natural skin tones, realistic exposure, and details in both highlights and shadows. "
    "Avoid harsh shadows and excessive color grading. Follow explicit scene lighting and color directions."
)


_HAILUO_SHORT_LIVE_ACTION_STYLE = (
    "Photoreal live action: soft light, moderate contrast, natural skin tones, detail in highlights and shadows."
)

_HAILUO_AUTHORED_LOOK = re.compile(
    r'(?im)^\s*[-*#>]*\s*(?:(?:영상|전체|비주얼)\s*)?(?:스타일|화풍|색감|색보정|명암|채도|조명)'
    r'\s*[:：]|^\s*[-*#>]*\s*(?:(?:visual|rendering|overall)\s+)?'
    r'(?:style|colou?r grade|lighting style|contrast|saturation)\s*[:：]'
    r'|\b(?:black[ -]and[ -]white|monochrome|cel[ -]shaded|anime|watercolou?r|'
    r'\dD animation|film noir|dramatic lighting|hard lighting|high[ -]contrast|low[ -]key lighting|'
    r'teal and orange)\b'
    r'|웹툰풍|만화풍|수채화풍|흑백\s*(?:영상|화면|톤|실사|스타일)|'
    r'(?:차가운|따뜻한|푸른|붉은)\s*[가-힣]*\s*톤(?:의)?\s*(?:조명|색감)|'
    r'(?:강한|높은|낮은|극적인)\s*(?:명암|대비|채도)'
)


_SCENE_PLAN_ROW = re.compile(r'^(Scene plan \d+, [^ ]+s) (.+)$')


_ACTION_ANGLES = re.compile(r'( headAngle=(-?\d+(?:\.\d+)?))( bowAngle=(-?\d+(?:\.\d+)?))$')


def _share_hailuo_action_angles(rows):
    default = 'Action defaults: headAngle=0 bowAngle=0.'
    output = []
    saved = 0
    for window, text in rows:
        if window is not None and not text.startswith(('camera ', 'intent ', 'continuity ', 'intended ')):
            match = _ACTION_ANGLES.search(text)
            if not match:
                return rows, None
            shortened = text[:match.start()] + ''.join(
                match[field] for field in (1, 3) if float(match[field + 1]) != 0)
            saved += len(text) - len(shortened)
            text = shortened
        output.append((window, text))
    return (output, default) if saved > len(default) + 1 else (rows, None)


def _compact_hailuo_camera_row(line):
    if camera := _HAILUO_CAMERA_POLICY.fullmatch(line):
        return f'{camera[1]} front of {camera[2]}; unobstructed focus; actor facing free'
    return line


_HAILUO_CAMERA_WINDOW = re.compile(
    r'^Scene plan \d+, (?P<start>[0-9.eE+-]+)–(?P<end>[0-9.eE+-]+)s (?P<camera>camera .+)$'
)


_HAILUO_CAMERA_FIELD = re.compile(r' (?P<name>[A-Za-z_]+)=')
_HAILUO_PLAN_OBJECT = re.compile(r'\b(?:requested_[a-zA-Z0-9_]+|candidate_\d+)\b')
_HAILUO_PLAN_WINDOW = re.compile(r'(?m)^Scene plan (\d+, [^ ]+s)')
_HAILUO_CONTINUITY = re.compile(r'(?m)^( *)(continuity) mode="continue"(?= |$)')
_HAILUO_DEFAULT_BOW = re.compile(r'(?m)^(  (?!intent |continuity ).+?) bowAngle=0$')


def _hailuo_camera_timeline(body):
    """Move verified camera rows to the global clock and merge continuous locked coverage."""
    scenes = []
    cameras = []
    for line in body.splitlines():
        match = _HAILUO_CAMERA_WINDOW.fullmatch(line)
        if not match:
            scenes.append(line)
            continue
        start, end, camera = match['start'], match['end'], match['camera']
        if (
            cameras and cameras[-1][1] == start and cameras[-1][2] == camera
            and ' movement="locked" ' in camera and ' transition="continuous" ' in camera
        ):
            cameras[-1] = (cameras[-1][0], end, camera, cameras[-1][3])
        else:
            cameras.append((start, end, camera, line))
    if not cameras:
        return body

    # Each camera field is generated from a JSON value. Keep common values once
    # and let individual windows explicitly override them when they differ.
    fields = []
    decoder = json.JSONDecoder()
    for _, _, camera, _ in cameras:
        row = {}
        offset = len('camera')
        while offset < len(camera):
            match = _HAILUO_CAMERA_FIELD.match(camera, offset)
            if not match:
                break
            try:
                _, end = decoder.raw_decode(camera, match.end())
            except ValueError:
                break
            row[match['name']] = camera[match.end():end]
            offset = end
        fields.append(row if offset == len(camera) else {})
    defaults = {}
    for key in ('movement', 'transition', 'azimuth', 'end_azimuth', 'elevation', 'directionPolicy'):
        if not all(key in row for row in fields):
            continue
        value, count = Counter(row[key] for row in fields).most_common(1)[0]
        if count >= 3:
            defaults[key] = value

    timeline = ['Camera timeline (global time):']
    if defaults:
        timeline.append('Camera defaults unless overridden: ' + ' '.join(f'{key}={value}' for key, value in defaults.items()))
    for (start, end, _, original), row in zip(cameras, fields):
        if defaults:
            brief = ' '.join(f'{key}={value}' for key, value in row.items() if defaults.get(key) != value)
        else:
            brief = _compact_hailuo_camera_row(original).split(' camera ', 1)[1]
        timeline.append(f'{start}–{end}s {brief}')
    return '\n'.join([*scenes, *timeline])


def _compact_hailuo_execution_plan(body):
    projected = _hailuo_camera_timeline(body)
    if projected == body:
        return body
    projected = _group_hailuo_scene_rows(projected)
    projected = _HAILUO_PLAN_WINDOW.sub(r'S\1', projected)
    projected = re.sub(r'(?m)^  (intent .+)$', lambda match: '  ' + ' '.join(match[1].split()), projected)
    notes = []
    if len(_HAILUO_CONTINUITY.findall(projected)) >= 3:
        projected = _HAILUO_CONTINUITY.sub(r'\1\2', projected)
        projected = re.sub(
            r'(?m)^( *)continuity outcome=("(?:[^"\\]|\\.)*")$',
            lambda match: match[1] + 'End state: ' + json.loads(match[2]),
            projected,
        )
        notes.append('Continuity mode is continue unless stated.')
    if len(_HAILUO_DEFAULT_BOW.findall(projected)) >= 5:
        projected = _HAILUO_DEFAULT_BOW.sub(r'\1', projected)
        notes.append('Action bowAngle=0 unless stated.')
    aliases = {}
    for label, count in Counter(_HAILUO_PLAN_OBJECT.findall(projected)).items():
        alias = f'@{len(aliases) + 1}'
        if (count - 1) * (len(label) - len(alias)) > len(alias) + 8 and alias not in projected:
            aliases[label] = alias
    if aliases:
        projected = _HAILUO_PLAN_OBJECT.sub(lambda match: aliases.get(match[0], match[0]), projected)
        notes.append('Plan IDs: ' + ', '.join(f'{alias}={label}' for label, alias in aliases.items()) + '.')
    first, remainder = projected.split('\n', 1)
    return '\n'.join((first, *notes, remainder))


def _group_hailuo_scene_rows(body):
    from ..previs.previs_reference import SCENE_PLAN_POLICY

    first, separator, remainder = body.partition('\n')
    if first != SCENE_PLAN_POLICY or not separator:
        return body
    lines = ['Silent plan: follow authored order, reactions and continuity; user directions override proxies.']
    rows = []
    for line in remainder.split('\n'):
        match = _SCENE_PLAN_ROW.fullmatch(_compact_hailuo_camera_row(line))
        rows.append(match.groups() if match else (None, line))
    rows, defaults = _share_hailuo_action_angles(rows)
    if defaults:
        lines.append(defaults)
    for window, group in groupby(rows, key=lambda row: row[0]):
        entries = [text for _, text in group]
        if window is None:
            lines.extend(entries)
        elif len(entries) == 1:
            lines.append(f'{window} {entries[0]}')
        else:
            lines.append(window + ':')
            lines.extend('  ' + text for text in entries)
    return '\n'.join(lines)


def _group_hailuo_completion(body):
    try:
        tasks = json.loads(body)
    except ValueError:
        return body
    if not isinstance(tasks, list):
        return body
    groups = {}
    for index, task in enumerate(tasks):
        if (not isinstance(task, dict) or not isinstance(task.get('instruction'), str)
                or set(task) - {'instruction', 'subjects', 'time', 'sourceCards'}):
            continue
        scope = {key: value for key, value in task.items() if key != 'subjects'}
        groups.setdefault(json.dumps(scope, sort_keys=True, ensure_ascii=False), []).append(index)
    replacements, skipped = {}, set()
    for indices in groups.values():
        if len(indices) < 2:
            continue
        scope = {key: value for key, value in tasks[indices[0]].items() if key != 'subjects'}
        replacements[indices[0]] = {**scope, 'subjectGroups': [tasks[i].get('subjects', []) for i in indices]}
        skipped.update(indices[1:])
    if not replacements:
        return body
    packed = [replacements.get(i, task) for i, task in enumerate(tasks) if i not in skipped]
    result = ('Each subject group is separate; [] applies generally.\n'
              + json.dumps(packed, ensure_ascii=False, separators=(',', ':')))
    return result if len(result) < len(body) else body


def _compact_hailuo_voice_rules(body):
    from ..audio.audio_policy import CONVERSATIONAL_VOICE_RULES, SPEECH_PROSODY_RULES
    from .policy import WAN_ASSIGNED_WORD_RULE, WAN_AUDIO_SCOPE

    rules = {
        CONVERSATIONAL_VOICE_RULES: (
            'React to other speakers; carry emotion across cuts. Use natural connected Korean for Korean lines. '
            + SPEECH_PROSODY_RULES + ' Keep the assigned voice, words and timing.'
        ),
        WAN_ASSIGNED_WORD_RULE: ('Use assigned words and performances only. Keep exact words, speaker, language, '
                                 'timing, order and repeats. Labels and directions stay silent.'),
        WAN_AUDIO_SCOPE: ('Keep requested or supplied audio, silence and levels. Use quiet setting ambience; '
                          'add no extra voices, music or foreground effects.'),
    }
    guidance, cues, remainder = body.partition('ASSIGNED CUES\n')
    return '\n'.join(rules.get(line, line) for line in guidance.split('\n')) + cues + remainder


def _pack_hailuo_visual_records(body, columns, instructions):
    try:
        records = json.loads(body)
    except ValueError:
        return body
    if not isinstance(records, list) or not records or any(
            not isinstance(record, dict) or record.keys() - columns.keys() for record in records
    ):
        return body
    rows = [[record.get(name) for name in columns] for record in records]
    table = '\n'.join((instructions, ' / '.join(columns.values()), *(
        json.dumps(row, ensure_ascii=False, separators=(',', ':')) for row in rows)))
    return table if len(table) < len(body) else body


def _compact_hailuo_repeated_sections(prompt, verified_sections):
    from .policy import (WAN_ASSET_RULE, WAN_CAMERA_STAGING_CAST_RULE, WAN_MP4_STAGING_RULE,
                         WAN_SHOT_BOUNDARY_RULE, WAN_UNLINKED_OBJECT_RULE, compact_hailuo_common_policy)
    from .segment_direction import SCREEN_FOCUS_CONTINUITY, SCREEN_FOCUS_REFERENCE

    references = {
        WAN_MP4_STAGING_RULE: ('Video 1 guides camera, framing, layout, paths and verified support/contact. '
                               'Honor authored order, reactions and continuity. Linked assets set appearance; omit proxy visuals.'),
        WAN_CAMERA_STAGING_CAST_RULE: 'Where Video 1 lacks performers, stage the written cast, timing and movements.',
        WAN_SHOT_BOUNDARY_RULE: ('Use only requested performers. Match scene-boundary framing, ease continuous camera moves '
                                 'and preserve explicit cuts.'),
        WAN_ASSET_RULE: ('Use each character image for face, age and body. CAST ASSETS/APPEARANCE TIMELINE styling '
                         'overrides image clothes and persists until changed. Never copy sheets, panels or proxy bodies.'),
        'IDs, headings and state labels are instructions, never on-screen text.': 'Keep instruction labels off-screen.',
        ('Reconstruct moments flagged by previs validation from the user request. '
         'Use the preview only where it agrees with those directions.'): (
            'Restore flagged moments from the user request; use matching preview details only.'
        ),
    }
    object_rules = {
        WAN_UNLINKED_OBJECT_RULE: ('Reuse matching objects already in the background; create only missing objects. '
                                  'Keep requested counts, placement, visibility, timing and asset bindings.'),
    }
    transforms = {
        'COMMON POLICIES': compact_hailuo_common_policy,
        'SHARED SCENE DIRECTION': _group_hailuo_scene_rows,
        'VISUAL COMPLETION FROM THE USER REQUEST': _group_hailuo_completion,
        'VOICE DIALOGUE': _compact_hailuo_voice_rules,
    }
    replacements = {
        'REFERENCES': references,
        'UNREFERENCED OBJECTS': object_rules,
        'SCREEN PRESENCE': {
            SCREEN_FOCUS_REFERENCE: 'Follow these framing targets where they match user direction.',
            SCREEN_FOCUS_CONTINUITY: 'Keep the same space. Focus changes alone imply no entrance, exit, cut or fade.',
        },
    }
    approved = None if verified_sections is None else {row['text'] for row in verified_sections}
    blocks = prompt.split('\n\n')
    for index, block in enumerate(blocks):
        heading, separator, body = block.partition('\n')
        if not separator or (approved is not None and block not in approved):
            continue
        if heading.startswith('PREVIS CORRECTIONS — '):
            new_body = _pack_hailuo_visual_records(
                body, {'time': 'seconds', 'subjects': 'subjects', 'target': 'target', 'instruction': 'fix'},
                'Apply each fix only to its time and targets; null means unspecified.')
        elif heading in transforms:
            new_body = transforms[heading](body)
            if heading == 'VISUAL COMPLETION FROM THE USER REQUEST':
                candidate = _pack_hailuo_visual_records(
                    body, {'time': 'seconds', 'subjects': 'subjects', 'sourceCards': 'source scenes',
                           'instruction': 'direction'},
                    'Each row applies to its own scope; null means unspecified.')
                if len(candidate) < len(new_body):
                    new_body = candidate
        elif heading in replacements:
            rules = replacements[heading]
            new_body = '\n'.join(rules.get(line, line) for line in body.split('\n'))
        else:
            continue
        blocks[index] = heading + separator + new_body
    return '\n\n'.join(blocks)


def compact_hailuo_prompt(prompt, *, verified_sections=None):
    """Compact generated policies without editing authored scene text."""
    from .event_delivery import _WAN_ACTING, _dialogue_audio_text
    from .policy import BACKGROUND_REBUILD_RULES

    policies = {
        _WAN_ACTING: (
            'From scene directions, carry each actor’s gaze, posture, expressions, breath and visible '
            'reactions across cuts until changed, even if the reference simplifies them.'
        ),
        BACKGROUND_REBUILD_RULES: (
            'Keep background architecture and furniture in place. Fit actors, props and camera within that layout '
            'while honoring actions, contacts, viewpoint and timing. Extend only newly revealed areas of the same space. '
            'Use natural parallax and honor cuts and location changes.'
        ),
        _dialogue_audio_text([]): (
            'No dialogue or speech-like mouth movement. Rest mouths except for requested wordless reactions '
            'at specified levels. Preserve requested effects and quiet setting ambience. '
            'Honor silence and sound levels. No unrequested music or foreground effects.'
        ),
    }
    compacted = _compact_hailuo_repeated_sections(prompt, verified_sections)
    lines = [_compact_hailuo_camera_row(policies.get(line, line)) for line in compacted.split('\n')]
    return '\n'.join(lines)


def _add_hailuo_visual_style(prompt, limit):
    if len(prompt) + 2 + len(_HAILUO_LIVE_ACTION_STYLE) <= limit:
        return prompt + '\n\n' + _HAILUO_LIVE_ACTION_STYLE
    return prompt + '\n\n' + _HAILUO_SHORT_LIVE_ACTION_STYLE


def _compact_hailuo_native_audio(body):
    from ..audio.audio_policy import SPEECH_PROSODY_RULES
    from .event_delivery import _DIALOGUE_ONLY_AUDIO
    from .policy import WAN_QUIET_AMBIENCE

    # Prepared jobs can still carry the previous generated policy verbatim.
    legacy_policy = (
        'Assigned speaker and exact line once, with stated pace and delivery. No speech outside assigned windows. '
        "Outside each character's own assigned dialogue windows, keep their lips closed except for requested "
        'nonverbal actions. Never read directions aloud. Preserve requested wordless reactions at the directed volume. '
        'Use only requested music and effects.\n' + SPEECH_PROSODY_RULES
        + ' For a visible assigned speaker, start articulating on the first audible syllable, match the lip shapes to the words, '
        'and return to a resting mouth immediately after the final audible syllable. Preserve requested wordless mouth movements.'
    )
    policy = legacy_policy if legacy_policy in body else _DIALOGUE_ONLY_AUDIO
    compact = body.replace(
        policy + '\n' + WAN_QUIET_AMBIENCE,
        'Only assigned speakers: exact lines once in-window. Directions stay silent. '
        + SPEECH_PROSODY_RULES + ' Natural cue-language pronunciation, including connected Korean speech. '
        'Lip-sync audible syllables, then rest outside own speech except for directed wordless actions. '
        'Keep directed wordless reactions at their specified levels. Honor explicit silence and sound levels. '
        'Quiet ambience; requested music/effects only.',
        1,
    )
    return re.sub(
        r'(?m)^([^\n]+?) is the on-screen character ([\w-]+)\. Voice profile: ',
        r'\1 = \2. Voice: ', compact,
    )


def _compact_hailuo_native_references(body):
    from .event_delivery import _EVENT_BACKGROUND
    from .policy import (BACKGROUND_REBUILD_RULES, WAN_MP4_STAGING_RULE,
                         WAN_UNLINKED_OBJECT_COMPACT_RULE, WAN_UNLINKED_OBJECT_RULE)

    lines = body.split('\n')
    if BACKGROUND_REBUILD_RULES in lines:
        lines = [line for line in lines if line != 'Use the image references for the depicted parts of each location.']
    background = ('Keep background architecture and furniture in place. Fit actors, props and camera within that layout '
                  'while honoring actions, contacts, viewpoint and timing. Extend only newly revealed areas of the same space. '
                  'Use natural parallax and honor cuts and location changes.')
    rules = {
        BACKGROUND_REBUILD_RULES: background,
        _EVENT_BACKGROUND: background,
        WAN_MP4_STAGING_RULE: ('Video 1 guides shots, moves, layout, paths and verified contact/support. Follow '
                              'authored action, timing, reactions and continuity. Linked assets set looks; omit proxies.'),
        WAN_UNLINKED_OBJECT_COMPACT_RULE: ('Reuse matching background props by role and position; create only missing ones. '
                                           'Keep counts, visibility, timing and asset bindings.'),
        WAN_UNLINKED_OBJECT_RULE: ('Reuse matching background props and count them toward requested totals. '
                                  'Generate only missing props; preserve positions, visibility and timing.'),
        'Maintain identity and resolved styling across shots and re-entry. Never reproduce reference panels.':
            'Keep identity and styling across shots and re-entry. No reference panels.',
        'Keep the authored setting and layout until a requested change.':
            'Keep setting and layout until directed to change.',
    }
    missing = [line.removeprefix('Unreferenced object ') for line in lines
               if line.startswith('Unreferenced object ')]
    if missing:
        first = next(index for index, line in enumerate(lines) if line.startswith('Unreferenced object '))
        lines = [line for line in lines if not line.startswith('Unreferenced object ')]
        lines.insert(first, 'Props without image refs:\n' + '\n'.join(missing))
    return '\n'.join(rules.get(line, line) for line in lines)


def _hailuo_source_context(body, authored):
    # Preserve deliberate repetitions inside a scene and across different scene IDs.
    # Only collapse adjacent copies of an entire sequence of numbered scene blocks.
    parts = re.split(r'(?m)(?=^(?:추가 요청사항:\n# |## (?:씬|장면|Scene)\s*\d+[.:]))', body)
    output = []
    for part in parts:
        output.append(part)
        for size in range(1, len(output) // 2 + 1):
            first, second = output[-2*size:-size], output[-size:]
            if (''.join(first + second).strip() not in authored and all(re.match(r'^(?:## |추가 요청사항:\n# )', block) for block in first)
                    and [b.rstrip() for b in first] == [b.rstrip() for b in second]):
                del output[-size:]
                output[-1] = second[-1]
                break
    return ''.join(output)


def _hailuo_spec_section(name, text, authored):
    from .policy import (WAN_MP4_STAGING_RULE, WAN_CAMERA_STAGING_CAST_RULE, WAN_SHOT_BOUNDARY_RULE,
                         WAN_ASSET_RULE, WAN_UNLINKED_OBJECT_RULE)
    from .segment_direction import SCREEN_FOCUS_CONTINUITY, SCREEN_FOCUS_REFERENCE

    heading, sep, body = text.partition('\n')
    if not sep:
        return text
    if name == 'user_context':
        return heading + sep + _hailuo_source_context(body, authored)
    if name == 'shared_scene_direction':
        return heading + sep + _compact_hailuo_execution_plan(body)
    if name == 'common_policies':
        from . import policy
        from ..policy.creative_policy import KOREAN_ATMOSPHERE_RULE
        brief = {
            policy._WAN_SCENE_SCOPE: '최신 원문·순서·시간 우선. 임의 인물·사건·자막 금지. 지정 글자·간판 유지.',
            policy._WAN_ACTION_CONTINUITY: '자세·접촉·지지·소유·외형 연속. 자연스러운 무게, 지정 정지·컷·시간 전환.',
            policy._WAN_BACKGROUND_CAST: '배경 인물은 옷과 머리를 다양하게, 지정 유니폼은 유지.',
            policy._WAN_ANATOMY: '회전·가림 중 체형과 관절 유지.',
            policy.INDEPENDENT_REACTION_RULES: '인물별 인과 반응, 지정 동시성·횟수 유지.',
            policy.NON_CHARACTER_ASSET_PRIORITY_RULES: '소품 재질·형태는 에셋 우선. 배경을 고정된 동일 공간으로 확장. 지정 시점·시차·장소 전환 유지. 요청 시에만 참조 구도 복제.',
            KOREAN_ATMOSPHERE_RULE: '미지정 배경은 자연스러운 한국 분위기. 지정 장소·시대·문화 우선.',
            policy.WAN_ASSIGNED_VOICE_AUDIO: '지정 음성·효과와 조용한 환경음. 무음·음량 준수. 미요청 음악·효과 금지.',
        }
        replacements = {policy.compact_hailuo_common_policy(line): short for line, short in brief.items()}
        replacements.update(brief)
        return heading + sep + '\n'.join(replacements.get(line, line) for line in body.splitlines())
    if name == 'visual_completion':
        try:
            rows = json.loads(body)
        except ValueError:
            return text
        brief = {'Compose the shot using the requested camera direction.': '요청 구도',
                 'Show the requested object, contact or transfer as part of the action.': '지정 소품·접촉·전달',
                 'Restore the requested setting, placement and continuity.': '설정·배치 연속성',
                 'Stage the requested action and movement naturally.': '자연스러운 지정 동작'}
        if not isinstance(rows, list) or not all(isinstance(row, dict) and isinstance(row.get('instruction'), str) for row in rows):
            return text
        for row in rows:
            row['instruction'] = brief.get(row['instruction'], row['instruction'])
        return heading + sep + _pack_hailuo_visual_records(json.dumps(rows, ensure_ascii=False, separators=(',', ':')),
            {'time':'seconds','subjects':'subjects','sourceCards':'scenes (0-based)','instruction':'direction'}, 'null = unspecified')
    if name == 'previs_corrections':
        packed = _pack_hailuo_visual_records(body, {'time': '초', 'subjects': '주체', 'target': '대상',
                                                'instruction': '연출'}, 'null=미지정')
        if packed == body:
            return text
        return '프리비즈 보완 (지정 시간·대상만, 무발화, 원문 우선)\n' + packed
    if name == 'cast_assets':
        try:
            rows = json.loads(body)
        except ValueError:
            return text
        if isinstance(rows, list):
            for row in rows:
                if (isinstance(row, dict) and row.get('images') and isinstance(row.get('label'), str)
                        and re.fullmatch(r'img_[a-zA-Z0-9._-]+\.(?:png|jpe?g|webp)', row['label'], re.I)):
                    del row['label']
            return heading + sep + json.dumps(rows, ensure_ascii=False, separators=(',', ':'))
    rules = {
        WAN_MP4_STAGING_RULE: '영상1은 구도·카메라·배치·동선·접촉 참고. 원문 사건 순서와 동시 반응 유지. 외형은 에셋 우선, 대역 표시 제외.',
        WAN_CAMERA_STAGING_CAST_RULE: '영상1에 빠진 인물도 지정 시점과 위치에 배치.',
        WAN_SHOT_BOUNDARY_RULE: '지정 인원만 등장. 명시한 컷 유지, 연속 샷 구도는 부드럽게 전환.',
        WAN_ASSET_RULE: '인물 이미지 한 장은 한 배역의 얼굴·나이·체형 참조. 지정 의상 우선, 변경 시점까지 유지. 참조 시트·분할·대역 노출 금지.',
        WAN_UNLINKED_OBJECT_RULE: '전용 에셋 없는 소품은 배경 내 일치 물체를 재사용하고 부족분만 생성. 수량·위치·등장 시간 유지.',
        SCREEN_FOCUS_REFERENCE: '원문과 일치하는 구도로 촬영.',
        SCREEN_FOCUS_CONTINUITY: '초점 이동 중 공간 유지. 등장·퇴장·컷·페이드는 원문에 따름.',
    }
    if name not in ('references', 'screen_presence', 'unreferenced_objects'):
        return text
    lines = []
    for line in body.splitlines():
        ids = re.search(r'Create a distinct cast identity for each: ([\w, ]+)\.', line)
        if ids:
            cast = ids[1].split(', ')
            generated = generated_character_direction(cast)
            if line in (generated, 'Use linked assets for their assigned roles. ' + generated):
                line = '미지정 외형은 배역별 생성: ' + ids[1] + '. 이미지 연결 배역은 고유 얼굴 유지. 외형·복장·위치·등퇴장 지속.'
        lines.append(rules.get(line, line))
    if name == 'screen_presence':
        presence = '\n'.join(lines)
        aliases = {}
        for ident, count in Counter(_HAILUO_PLAN_OBJECT.findall(presence)).items():
            alias = f'#{len(aliases)+1}'
            if alias not in presence and (count-1)*(len(ident)-len(alias)) > len(alias)+5:
                aliases[ident] = alias
        if aliases:
            legend = ', '.join(alias+'='+ident for ident, alias in aliases.items())
            presence = _HAILUO_PLAN_OBJECT.sub(lambda m: aliases.get(m[0], m[0]), presence)
            return heading + sep + legend + '\n' + presence
    return heading + sep + '\n'.join(lines)


def _hailuo_spec_prompt(prompt, sections, authored):
    # Replace only complete verified sections in order. Keep suffixes and all unmatched input.
    parts, offset = [], 0
    for section in sections or ():
        text = section['text']
        pos = prompt.find(text, offset)
        if pos < 0 or (pos and prompt[pos-2:pos] != '\n\n'):
            continue
        end = pos + len(text)
        if end < len(prompt) and not prompt[end:].startswith('\n'):
            continue
        projected = _hailuo_spec_section(section.get('name'), text, authored)
        parts.extend((prompt[offset:pos], projected if len(projected) < len(text) else text))
        offset = end
    return ''.join(parts) + prompt[offset:]


def compress_hailuo_submission(prompt, *, limit, verified_sections=None, has_spoken_cues=False,
                               authored_prompt=None):
    """Apply H3 defaults and compact over-limit prompts without editing authored sections."""
    from ..audio.audio_policy import SPEECH_PROSODY_RULES
    from .event_delivery import _GAZE_POLICY, _WAN_ACTING

    blocks = prompt.split('\n\n')
    camera_plan = next((row['text'] for row in verified_sections or ()
                        if row.get('name') == 'shared_scene_direction' and row['text'] in blocks), '')
    compact_plan = _compact_hailuo_execution_plan(camera_plan) if camera_plan else ''
    if camera_plan.startswith('SHARED SCENE DIRECTION\n'):
        compact_plan = 'SHARED SCENE DIRECTION\n' + _compact_hailuo_execution_plan(camera_plan.split('\n', 1)[1])
    sections = []
    for section in verified_sections or ():
        name, body = section.get('name'), section['text']
        updated = body
        if name == 'dialogue_audio' and compact_plan != camera_plan:
            updated = _compact_hailuo_native_audio(body)
        elif name == 'shared_scene_direction' and body == camera_plan:
            updated = compact_plan
        elif compact_plan != camera_plan:
            if name == 'references':
                updated = _compact_hailuo_native_references(body)
            elif name == 'acting_policy' and body == _WAN_ACTING:
                updated = 'Carry each actor’s directed gaze, posture, expression, breath and reactions across cuts, even if proxies simplify them.'
            elif name == 'gaze_policy' and body in (
                    _GAZE_POLICY, 'Carry the intended gaze through changes of framing; only look into the lens when the scene explicitly directs it.'):
                updated = 'Look into the lens only when directed.'
        if updated != body and body in blocks:
            blocks[blocks.index(body)] = updated
            section = {**section, 'text': updated}
        sections.append(section)
    prompt = '\n\n'.join(blocks)
    verified_sections = sections
    if has_spoken_cues and SPEECH_PROSODY_RULES not in prompt:
        with_pace = prompt + '\n\n' + SPEECH_PROSODY_RULES
        if len(with_pace) <= limit:
            prompt = with_pace
    authored = prompt if authored_prompt is None else authored_prompt
    use_default_look = not _HAILUO_AUTHORED_LOOK.search(authored)
    use_default_look = use_default_look and not any(
        line in (_HAILUO_LIVE_ACTION_STYLE, _HAILUO_SHORT_LIVE_ACTION_STYLE) for line in prompt.splitlines()
    )

    def with_style(body):
        return _add_hailuo_visual_style(body, limit) if use_default_look else body

    submitted = with_style(prompt)
    if len(submitted) <= limit:
        return submitted, []
    submitted = with_style(compact_hailuo_prompt(prompt, verified_sections=verified_sections))
    lengths = [len(submitted)]
    verified = {row['text']: row.get('name') for row in verified_sections or ()}
    blocks = prompt.split('\n\n')
    passes = (
        {'shared_scene_direction': _group_hailuo_scene_rows},
        {'dialogue_audio': _compact_hailuo_native_audio, 'references': _compact_hailuo_native_references},
    )
    for transforms in passes:
        if lengths[-1] <= limit:
            break
        for index, block in enumerate(blocks):
            transform = transforms.get(verified.get(block))
            if transform:
                blocks[index] = transform(block)
        candidate = with_style(compact_hailuo_prompt('\n\n'.join(blocks), verified_sections=verified_sections))
        if len(candidate) < len(submitted):
            submitted = candidate
        lengths.append(len(submitted))
    if lengths[-1] > limit and verified_sections:
        spec = _hailuo_spec_prompt(prompt, verified_sections, authored_prompt or '')
        candidate = with_style(compact_hailuo_prompt(spec, verified_sections=verified_sections))
        if len(candidate) < len(submitted):
            submitted = candidate
            lengths[-1] = len(candidate)
    return submitted, lengths


def finalize_submission_prompt(prompt, cues=(), *, segmented=False, user_template=False, preserve_context=False, wan_single=False):
    """Project verified directions to the provider without mutating their source."""
    report = {'beforeCharacters': len(prompt), 'afterCharacters': len(prompt),
              'removedSpeechActions': 0, 'removedDialogueLines': 0}
    if wan_single:
        report['sharedBackgroundDuplicates'] = 0
    if user_template or not (cues or wan_single):
        return prompt, report
    timed = [cue for cue in cues if cue.get('speakers') and cue.get('text')
             and cue.get('start') is not None and cue.get('end') is not None]
    windows = [(actor, cue['start'], cue['end'], cue.get('language'))
               for cue in timed if cue.get('mode', 'speech') == 'speech'
               for actor in cue['speakers']]
    literals = sorted({cue['text'] for cue in timed if isinstance(cue['text'], str)
                       and cue['text'].strip() and '\n' not in cue['text']}, key=lambda text: (-len(text), text))
    # Match only complete standalone dialogue lines. Prose and labeled or timed
    # directions may contain additional intent and remain in the submitted text.
    literal_pattern = '|'.join(re.escape(text) for text in literals)
    dialogue_line = (re.compile(rf'(?>{literal_pattern})(?:[ \t]+(?>{literal_pattern}))*')
                     if literals and not preserve_context else None)
    sections = list(_SUBMISSION_SECTIONS.finditer(prompt))
    if not any(mark['name'] == ('CLIP AUDIO' if segmented else 'VOICE DIALOGUE') for mark in sections):
        windows, dialogue_line = [], None
    explicit_cues = {(cue['speakers'][0], cue['start'], cue['end'], cue['text']) for cue in timed
                     if len(cue['speakers']) == 1 and cue.get('mode', 'speech') == 'speech'
                     and cue.get('repeatCount', 1) == 1}
    cue_line = re.compile(r'^[-*]?\s*대사\s*:\s*([^\s():]+)\s*\((\d+(?:\.\d+)?)\s*[~–]\s*'
                          r'(\d+(?:\.\d+)?)초\)\s*:\s*"([^"\n]+)"$')
    pieces = []
    last = 0
    for index, mark in enumerate(sections):
        end = sections[index + 1].start() if index + 1 < len(sections) else len(prompt)
        body = prompt[mark.end():end]
        if mark['name'] == 'KEY ACTIONS' and windows and not segmented:
            body, removed = _remove_redundant_speech_actions(body, windows)
            report['removedSpeechActions'] += removed
        elif mark['name'] == 'USER CONTEXT' and (dialogue_line or wan_single):
            lines = []
            for line in body.splitlines(keepends=True):
                match = cue_line.fullmatch(line.strip()) if wan_single and dialogue_line else None
                matched_cue = bool(match and (match[1], float(match[2]), float(match[3]), match[4]) in explicit_cues)
                if dialogue_line and (matched_cue or dialogue_line.fullmatch(line.strip())):
                    report['removedDialogueLines'] += 1
                else:
                    lines.append(line)
            body = ''.join(lines)
            if wan_single and not segmented and not preserve_context:
                body, report['sharedBackgroundDuplicates'] = _share_scene_background(body)
        else:
            continue
        pieces.extend((prompt[last:mark.end()], body))
        last = end
    final = ''.join([*pieces, prompt[last:]])
    report['afterCharacters'] = len(final)
    return final, report


def generated_character_direction(object_ids):
    """Give characters without reference images a consistent, authored appearance."""
    return (f"Create a distinct cast identity for each: {', '.join(sorted(object_ids))}. "
            'Use the scene and resolved styling. Reserve each referenced face for its assigned role. '
            'Keep the same face, hair and build throughout, '
            'and keep wardrobe until a directed change. Keep each role’s position across viewpoints; '
            'follow its directed movement, entrance and visibility.')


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
        text = ('Use linked assets for their assigned roles. ' if resolved else '') + generated_character_direction(unbound)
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

    from ..scene.scene_intent import _source_time_range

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

    assembler = _PROMPT_ASSEMBLERS.get(profile)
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
            if profile in SEEDANCE_PROFILES:
                policy = compact_seedance_policy(name, body, policy).strip()
            elif profile == 'hailuo-03' and revision >= 8:
                from .policy import compact_hailuo_common_policy

                policy = (compact_hailuo_common_policy(body) if name == 'common_policies'
                          else _compact_hailuo_voice_rules(policy))
            row['text'] = header + '\n' + policy

    def project(value):
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                if profile in SEEDANCE_PROFILES:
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
                            profile in SEEDANCE_PROFILES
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

    if revision == WAN_OPENING_TEXT_REVISION:
        # Seedance and WAN MP4 have independent representations. This projection
        # only runs for the WAN opening-image text budget.
        voice = next((row for row in compact if row['name'] == 'voice_dialogue'), None)
        notes = next((row for row in compact if row['name'] == 'performance_notes'), None)
        if voice and 'ASSIGNED CUES\n[{' in voice['text']:
            prefix, tail = voice['text'].split('ASSIGNED CUES\n', 1)
            cues, end = json.JSONDecoder().raw_decode(tail)
            visible_cues = []
            for cue in cues:
                row = {key: value for key, value in cue.items()
                       if key not in ('sourceScene', 'order', 'utteranceId')}
                if row.get('voiceRefs') == row.get('speakers'):
                    row.pop('voiceRefs', None)
                if 'start' in row and 'end' in row:
                    row.pop('sceneInterval', None)
                visible_cues.append(row)
            cue_table = pack(visible_cues)
            voice['text'] = prefix + 'ASSIGNED CUES\n' + encode(cue_table) + tail[end:]
            if isinstance(cue_table, dict) and not uses_tables:
                voice['text'] = voice['text'].replace(
                    'ASSIGNED CUES\n', 'Cue rows follow the column order.\nASSIGNED CUES\n', 1)
            if notes:
                header, _, body = notes['text'].rpartition('\n')
                entries = json.loads(body)
                for note in entries:
                    index = note.get('cue')
                    if type(index) is int and 1 <= index <= len(cues):
                        cue = cues[index - 1]
                        for field in ('utteranceId', 'speakers'):
                            if note.get(field) == cue.get(field):
                                note.pop(field, None)
                notes['text'] = header + '\n' + encode(pack(entries))
    if assembler is not None:
        return assembler(compact, profile=profile, revision=revision, has_mp4=bool(mp4_samples))
    return compact
