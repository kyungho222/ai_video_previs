"""Request one source-grounded release for a failed hand reservation."""
from copy import deepcopy
import json

from ..scene.scene_recovery import recover_scene
from ..scene.scene_response_adapter import extract_scene_object
from ..scene.scene_intent import source_scene_sections


async def repair_missing_release(request, model, direction, source, duration, titles, conflict, audit):
    beats = direction['beats']
    actor, held, hand = conflict['subject'], conflict['heldProp'], conflict['hand']
    fields = {
        'beat': {'type': 'integer'},
        'action': {'type': 'string', 'enum': ['throw_arm', 'reach', 'hold', 'unconfirmed']},
        'sourceQuote': {'type': 'string'},
    }
    body = {
        'model': model,
        'instructions': (
            'Repair the missing ownership transition only when the source says the held prop leaves this hand. '
            'Select the zero-based beat where it leaves, a verbatim source quote, and the physical action: '
            'throw_arm for throwing or shooting, reach for setting down, hold for letting go at rest. '
            'Use unconfirmed when the source is ambiguous or needs a transfer, not a release. '
            'Preserve the subsequent acquisition and its timing.'
        ),
        'input': [{'role': 'user', 'content': json.dumps({
            'source': source, 'conflict': conflict, 'initialOwnership': direction.get('initialOwnership', []),
            'beats': [{'beat': index, 'intent': beat.get('intent'), 'actions': [
                {k: a[k] for k in ('subject', 'action', 'hand', 'target', 'ownership') if k in a}
                for a in beat['actions']]} for index, beat in enumerate(beats)],
        }, ensure_ascii=False)}],
        'text': {'format': {'type': 'json_schema', 'name': 'previs_release_repair', 'strict': True,
                            'schema': {'type': 'object', 'properties': fields, 'required': list(fields),
                                       'additionalProperties': False}}},
    }
    response = await request('responses', body, stage_label='프리비즈 손 점유 설계 보정')
    proposal = extract_scene_object(response)
    audit['proposal'] = proposal
    index, action, quote = (proposal.get(key) for key in fields)
    if type(index) is not int or not 0 <= index < len(beats) or action not in ('throw_arm', 'reach', 'hold'):
        raise ValueError('no supported release proposed')
    beat = beats[index]
    cards = source_scene_sections(source)
    card = beat.get('card')
    evidence = cards[card]['text'] if type(card) is int and 0 <= card < len(cards) else source
    if not isinstance(quote, str) or not quote.strip() or quote not in evidence:
        raise ValueError('release lacks source evidence in the selected scene')
    anchor = next((a for a in beat['actions'] if a['subject'] == actor and 'position' in a and 'yaw' in a), None)
    if anchor is None:
        raise ValueError('release actor has no staging in selected beat')
    amended = deepcopy(direction)
    amended['beats'][index]['actions'].append({
        'subject': actor, 'action': action, 'target': held, 'hand': hand, 'ownership': 'release',
        'position': anchor['position'], 'yaw': anchor['yaw'], 'role': 'performer',
    })
    result = recover_scene(amended, source=source, duration=duration, titles=titles)
    actor_tracks = [t for t in result['execution']['tracks'] if t.get('subject') == actor
                    and (t.get('hand') or 'right') == hand]
    acquired = any(t.get('action') == 'hold' and t.get('target') == conflict['target']
                   and abs(t['start'] - conflict['start']) < 1e-6 for t in actor_tracks)
    released = any(t.get('action') == action and t.get('target') == held and t.get('ownership') == 'release'
                   and t['end'] <= conflict['start'] + 1e-6 for t in actor_tracks)
    if not (released and acquired):
        raise ValueError('compiled release and subsequent acquisition were not both preserved')
    return result
