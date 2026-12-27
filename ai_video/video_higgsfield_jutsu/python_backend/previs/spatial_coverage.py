"""Validate source-backed coverage before spatial execution is committed."""
from copy import deepcopy
import json
import re

import httpx

from ..scene.contract_validation import contract_issues
from ..scene.scene_intent import source_scene_sections
from ..scene.scene_response_adapter import extract_scene_object

COVERAGE_REPAIR_STAGE = 'previs_spatial_coverage_repair'
_WINDOW = re.compile(r'창\s*(?:밖|너머)|(?:through|beyond|out of) (?:the )?window', re.I)
_WINDOW_SCENERY = re.compile(
    r'풍경|보인다|보이는|비친|펼쳐진|드러|보여|카메라|(?:팬|전환)(?:한다|하며|하여)|'
    r'\b(?:camera|shot|scenery|landscape|visible|reveal|show|pan)\b', re.I)
_MOVEMENT = re.compile(r'통과|지나|건너|이동|걸어|\b(?:cross|through|walk|enter)\w*\b', re.I)
_CONNECTED = re.compile(r'연결|이어진|복도|옆\s*방|\b(?:adjacent|connected|corridor|hallway|next room)\b', re.I)
_NEGATED = re.compile(r'(?:제외|없(?:이|는|다)|않|금지)|\b(?:no|not|without|never)\b', re.I)
_ENVIRONMENT = {
    'flowers': re.compile(r'꽃(?:들|이|을|과|\s|$)|\bflowers?\b', re.I),
    'tree': re.compile(r'나무(?:들|가|와|를|의|\s|$)|\btrees?\b', re.I),
    'plant': re.compile(r'화분|관엽식물|관목|수풀|\b(?:shrub|bush|potted plant)s?\b', re.I),
}
_CAMERA = {
    'pan': re.compile(r'팬\s*(?:샷|촬영|한다|하며|하여|이동|\()|\bpan(?:s|ning)?\b', re.I),
    'track': re.compile(r'트래킹|추적\s*(?:샷|촬영)|\btrack(?:ing)?\s+shot\b', re.I),
}


def source_coverage(source):
    """Extract only literal, affirmative requirements independently of model output."""
    from ..scenario.sections import mask_dialogue

    requirements = []
    for card, section in enumerate(source_scene_sections(source) or [{'text': source}]):
        text = mask_dialogue(section['text'])
        seen = set()
        for match in re.finditer(r'[^.!?。\n]+', text):
            clause = match[0].strip()
            if not clause or clause.startswith('#') or _NEGATED.search(clause):
                continue
            kinds = []
            if _WINDOW.search(clause) and _WINDOW_SCENERY.search(clause):
                kinds.append(('window_view', None))
            if _MOVEMENT.search(clause) and _CONNECTED.search(clause):
                kinds.append(('connected_travel', None))
            kinds.extend(('environment', role) for role, expression in _ENVIRONMENT.items() if expression.search(clause))
            kinds.extend(('camera', movement) for movement, expression in _CAMERA.items() if expression.search(clause))
            for kind, value in kinds:
                if (kind, value) not in seen:
                    seen.add((kind, value))
                    requirements.append({'card': card, 'kind': kind, 'value': value, 'quote': clause})
    return requirements


def assess_coverage(proposal, requirements, *, direction=None):
    areas = {row['id']: row for row in proposal.get('areas', ())}
    links = [row for row in proposal.get('openings', ())
             if row['from'] in areas and row['to'] in areas and row['from'] != row['to']]
    environment = [row for row in proposal.get('environment', ()) if row['area'] in areas]
    shots = proposal.get('shots', ())
    checks = []
    for req in requirements:
        kind, value, card = req['kind'], req['value'], req['card']
        if kind == 'window_view':
            targets = {row['to'] for row in links if row['kind'] == 'window'
                       and areas[row['from']]['kind'] == 'interior' and areas[row['to']]['kind'] == 'exterior'}
            present = bool(targets & {row['area'] for row in environment})
        elif kind == 'connected_travel':
            present = any(row['kind'] in ('door', 'open')
                          and areas[row['from']]['kind'] == areas[row['to']]['kind'] == 'interior'
                          for row in links)
        elif kind == 'environment':
            present = any(row['kind'] == value or _ENVIRONMENT[value].search(row['label'])
                          for row in environment)
        elif direction is not None:
            present = any(row.get('card', i) == card and row.get('camera', {}).get('movement') == value
                          for i, row in enumerate(direction.get('beats', ())))
            present |= value == 'pan' and any(row['sourceCard'] == card and row['mode'] == 'pan_to_space'
                                              for row in shots)
        else:
            continue
        checks.append({**req, 'status': 'represented' if present else 'missing'})
    return checks


def complete_known_environment(proposal, requirements, registered, source=''):
    """Materialize an explicit furnishing only when its semantic area is unique."""
    from ..scene.scene_execution_links import _mentions_entity

    proposal = deepcopy(proposal)
    areas = {row['id']: row for row in proposal['areas']}
    existing_ids = {row['id'] for row in proposal['environment']} | set(areas) | {row['id'] for row in registered}
    from ..resources.scene_props import scene_prop_key
    repairs = []
    views = [row for row in requirements if row['kind'] == 'window_view']
    indoors = [key for key,row in areas.items() if row['kind'] == 'interior']
    outdoors = [key for key,row in areas.items() if row['kind'] == 'exterior']
    windows = [row['id'] for row in registered if row.get('kind') == 'prop' and scene_prop_key(row) == 'window']
    if views and len(indoors) == len(windows) == 1 and len(outdoors) <= 1:
        view = views[0]
        outdoor = outdoors[0] if outdoors else 'source_window_exterior'
        existing_link = any(row['kind'] == 'window' and row['to'] == outdoor for row in proposal['openings'])
        if not existing_link and (outdoors or outdoor not in existing_ids):
            if not outdoors:
                area = {'id':outdoor,'label':'창밖 공간','kind':'exterior','sourceQuote':view['quote'],'imageId':''}
                areas[outdoor] = area
                proposal['areas'].append(area)
                existing_ids.add(outdoor)
            proposal['openings'].append({'from':indoors[0],'to':outdoor,'kind':'window',
                                         'objectId':windows[0],'sourceQuote':view['quote']})
            repairs.append({'id':windows[0],'area':outdoor,'card':view['card'],'method':'unique_window_link'})
    missing = [row for row in assess_coverage(proposal, requirements)
               if row['kind'] == 'environment' and row['status'] == 'missing']
    cards = source_scene_sections(source) or [{'text':source}]
    for row in missing:
        role, card = row['value'], row['card']
        quote = row['quote']
        names = {key for key, area in areas.items() if area['label'].casefold() in quote.casefold()}
        exterior = {key for key, area in areas.items() if area['kind'] == 'exterior'}
        filmed = {shot['area'] for shot in proposal['shots'] if shot['sourceCard'] == card}
        window_targets = {link['to'] for link in proposal['openings'] if link['kind'] == 'window'
                          and link['to'] in exterior}
        outdoor_card = any(req['kind'] == 'window_view' and req['card'] == card for req in requirements)
        anchors = {obj['id'] for obj in registered if obj.get('kind') == 'prop' and _mentions_entity(quote, obj)}
        anchored = {item['area'] for item in proposal['environment'] if item.get('objectId') in anchors}
        if not anchored:
            text = cards[card]['text'] if card < len(cards) and cards[card]['text'] else quote
            anchors = {obj['id'] for obj in registered if obj.get('kind') == 'prop' and _mentions_entity(text, obj)}
            anchored = {item['area'] for item in proposal['environment'] if item.get('objectId') in anchors}
        candidates = (window_targets if outdoor_card else set()) or names or filmed or anchored or set(areas)
        if len(candidates) != 1:
            continue
        area = next(iter(candidates))
        if area not in areas:
            continue
        label = _ENVIRONMENT[role].search(quote).group().strip()
        ident = f'environment_{role}_{card}'
        if ident in existing_ids:
            continue
        installed = [obj['id'] for obj in registered if obj.get('kind') == 'prop'
                     and _ENVIRONMENT[role].search(obj.get('label') or '')]
        if len(installed) > 1:
            continue
        item = {'id': ident, 'area': area, 'label': label, 'kind': role, 'placement': 'edge',
                'sourceQuote': quote, 'imageId': '', 'objectId': installed[0] if installed else ''}
        proposal['environment'].append(item)
        repairs.append({'id': ident, 'area': area, 'card': card, 'method': 'literal_and_unique_area'})
        existing_ids.add(ident)
    if len(views) == 1 and len(windows) == 1:
        card = views[0]['card']
        targets = {row['to'] for row in proposal['openings'] if row['kind'] == 'window'
                   and row['objectId'] == windows[0] and areas.get(row['to'],{}).get('kind') == 'exterior'}
        explicit_pan = any(req['kind'] == 'camera' and req['card'] == card and req['value'] == 'pan'
                           for req in requirements)
        if explicit_pan and len(targets) == 1 and not any(row['sourceCard'] == card for row in proposal['shots']):
            area = next(iter(targets))
            proposal['shots'].append({'sourceCard':card,'area':area,'targetId':'','mode':'pan_to_space',
                                       'sourceQuote':views[0]['quote']})
            repairs.append({'area':area,'card':card,'method':'explicit_window_pan'})
    return proposal, repairs


def merge_spatial_patch(proposal, patch, requirements, source, registered_ids):
    """An additive patch can address missing spatial requirements, without replacing known rows."""
    from .full_space import spatial_schema
    from .space_prototype.space import identifier

    if contract_issues(patch, spatial_schema(strict=True)):
        raise ValueError('spatial patch schema mismatch')
    result = deepcopy(proposal)
    area_ids = {row['id'] for row in proposal['areas']}
    new_ids = {row['id'] for row in patch['areas']}
    old_env = {row['id'] for row in proposal['environment']}
    env_ids = {row['id'] for row in patch['environment']}
    if (area_ids & new_ids or old_env & env_ids or len(new_ids) != len(patch['areas'])
            or len(env_ids) != len(patch['environment']) or (area_ids | new_ids) & (old_env | env_ids)
            or any(not identifier(key) for key in new_ids | env_ids)):
        raise ValueError('spatial patch attempted to replace or duplicate existing IDs')
    area_ids |= new_ids
    missing = [row for row in assess_coverage(proposal, requirements) if row['status'] == 'missing']
    target_cards = {row['card'] for row in missing}
    cards = source_scene_sections(source) or [{'text': source}]
    excerpts = [cards[i]['text'] for i in target_cards if i < len(cards)]
    def supported(row):
        return bool(row['sourceQuote'].strip() and any(row['sourceQuote'] in text for text in excerpts))

    for row in patch['areas']:
        if not supported(row) or row['imageId']:
            raise ValueError('added area lacks source evidence')
    for row in patch['openings']:
        pair = (row['from'], row['to'], row['kind'])
        if (not supported(row) or row['from'] not in area_ids or row['to'] not in area_ids
                or row['from'] == row['to'] or row['objectId'] not in registered_ids
                or any(pair == (old['from'], old['to'], old['kind']) for old in result['openings'])):
            raise ValueError('added opening is ambiguous or unregistered')
        result['openings'].append(row)
    for row in patch['environment']:
        if (not supported(row) or row['area'] not in area_ids or row['imageId']
                or row['objectId'] and row['objectId'] not in registered_ids):
            raise ValueError('added environment lacks source evidence or a resolved reference')
    for row in patch['shots']:
        if (row['sourceCard'] not in target_cards or row['area'] not in area_ids or not supported(row)
                or row['targetId'] and row['targetId'] not in registered_ids | old_env | env_ids
                or any(old['sourceCard'] == row['sourceCard'] for old in proposal['shots'])):
            raise ValueError('added shot changes an existing camera decision or lacks evidence')
    for key in ('areas','environment','shots'):
        result[key].extend(patch[key])
    if contract_issues(result,spatial_schema()):
        raise ValueError('spatial patch exceeded the contract limit')
    after = [row for row in assess_coverage(result, requirements) if row['status'] == 'missing']
    if len(after) >= len(missing):
        raise ValueError('spatial patch did not close a missing requirement')
    return result


async def complete_spatial_coverage(request, job, proposal, source, registry, emit):
    from .full_space import spatial_schema

    requirements = job.get('requiredSpatialCoverage') or source_coverage(source)
    if contract_issues(proposal, spatial_schema()):
        return proposal
    proposal, python_repairs = complete_known_environment(proposal, requirements, registry['objects'], source)
    checks = assess_coverage(proposal, requirements)
    remaining = [row for row in checks if row['status'] == 'missing']
    report = {'checks': checks, 'pythonRepairs': python_repairs, 'status': 'missing' if remaining else 'represented'}
    job['spatialCoverage'] = report
    if not remaining or request is None:
        return proposal
    cards = source_scene_sections(source) or [{'text': source}]
    indices = {row['card'] for row in remaining}
    registered_ids = {row['id'] for row in registry['objects']}
    payload = {'missing': remaining, 'cards': {i: cards[i]['text'] for i in sorted(indices) if i < len(cards)},
               'existing': {k: [{field: value for field, value in row.items()
                                  if field in ('id','label','kind','area','from','to','sourceCard','mode','targetId')}
                                 for row in proposal[k]] for k in ('areas','openings','environment','shots')},
               'objects': [{'id':row['id'],'label':row['label'],'kind':row['kind']} for row in registry['objects']]}
    try:
        response = await request('responses', {
            'model': job['initialDesignModel'], 'max_output_tokens': 1600,
            'instructions': ('Add only source-backed areas, links, scenery or environmental shots necessary for '
                             'the listed missing requirements. Each output array contains additions only; reuse '
                             'existing IDs by reference. Reference a real registered window or door for an opening. '
                             'Do not reauthor actions, camera shots already present, or earlier decisions. '
                             'Use exact quotations from the relevant source card. Leave imageId empty.'),
            'input': json.dumps(payload, ensure_ascii=False, separators=(',',':')),
            'text': {'format': {'type': 'json_schema','name':'previs_spatial_coverage_patch',
                                'strict': True,'schema': spatial_schema(strict=True)}},
        }, stage_label=COVERAGE_REPAIR_STAGE)
        patch = extract_scene_object(response)
        updated = merge_spatial_patch(proposal, patch, requirements, source, registered_ids)
    except (ValueError, TypeError, KeyError, RuntimeError, OSError, httpx.HTTPError) as error:
        report['repair'] = {'status':'rejected','reason':str(error)[:220]}
        emit('log', '[previs-space] 누락 항목 보완 미채택 · ' + report['repair']['reason'])
        return proposal
    report['repair'] = {'status': 'accepted', 'additions': {k:len(v) for k,v in patch.items()}}
    report['checks'] = assess_coverage(updated, requirements)
    report['status'] = 'missing' if any(row['status'] == 'missing' for row in report['checks']) else 'represented'
    return updated
