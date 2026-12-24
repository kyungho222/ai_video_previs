"""Resolve source-backed spatial anchors before calculating layout."""
from copy import deepcopy
import re

from ..layout.prop_layout import default_prop_spec
from ..resources.scene_props import scene_prop_key
from ..scene.scene_execution_links import _mentions_entity


def _registered_fixture(identity, label, kind, position):
    size, color = default_prop_spec(kind)
    return {'id': identity, 'label': label, 'kind': 'prop', 'shape': 'box', 'position': position,
            'yaw': 0., 'color': color, 'size': size, 'sizeMode': 'dimensions'}


def resolve_spatial_anchors(job, plan, proposal, source):
    """Preserve scoped evidence when a flat semantic response loses an object."""
    if not isinstance(proposal, dict) or not all(isinstance(proposal.get(key), list)
                                                for key in ('areas', 'openings', 'environment', 'shots')):
        return proposal, []
    proposal = deepcopy(proposal)
    registry = {row['id']: row for row in (job.get('objectRegistry') or {}).get('objects', ())}
    present = {row['id']: row for row in plan['subjects']}
    areas = {row['id']: row for row in proposal['areas']}
    images = {row['id'] for row in job.get('spatialBackgroundImages', ()) if row.get('status') == 'submitted'}
    changes = []
    for env in proposal['environment']:
        ident = env.get('objectId')
        obj = registry.get(ident)
        quote = env.get('sourceQuote')
        if (ident in present or not obj or obj.get('kind') != 'prop' or not quote
                or quote not in source or not _mentions_entity(quote, obj)):
            continue
        offset = len([row for row in present.values() if row['kind'] == 'prop'])
        kind = scene_prop_key(obj['label'])
        pos = [(offset//2+1)*1.25*(-1 if offset%2==0 else 1), 1.35, 0.]
        fixture = _registered_fixture(ident, obj['label'], kind, pos)
        present[ident] = fixture
        plan['subjects'].append(fixture)
        changes.append({'kind': 'registered_fixture_restored', 'id': ident, 'sourceQuote': quote})

    from .spatial_coverage import source_coverage
    requested_view = any(row['kind'] == 'window_view' for row in source_coverage(source))
    interiors = [row for row in areas.values() if row['kind'] == 'interior']
    doors = [row for row in present.values() if row['kind'] == 'prop' and scene_prop_key(row) == 'door']
    if (len(interiors) == 2 and len(doors) == 1
            and not any(row.get('kind') == 'door' for row in proposal['openings'])):
        from ..scene.scene_passage import _passage_clauses
        from ..scene.scene_intent import source_scene_sections

        labels = [row['label'].casefold() for row in interiors]
        candidates = []
        for card in source_scene_sections(source):
            for quote, direction in _passage_clauses(card['text']):
                lower = quote.casefold()
                offsets = [lower.find(label) for label in labels]
                if (direction == 'across' and _mentions_entity(quote, doors[0])
                        and min(offsets) >= 0 and offsets[0] != offsets[1]):
                    first, second = sorted(range(2), key=lambda i: offsets[i])
                    candidates.append((interiors[first]['id'], interiors[second]['id'], quote))
        if len(candidates) == 1:
            left, right, quote = candidates[0]
            proposal['openings'].append({'kind': 'door', 'from': left, 'to': right,
                                         'objectId': doors[0]['id'], 'sourceQuote': quote})
            changes.append({'kind': 'source_door_link_resolved', 'id': doors[0]['id'], 'sourceQuote': quote})
    for opening in proposal['openings']:
        kind = opening.get('kind')
        if kind not in ('door', 'window') or opening.get('from') not in areas or opening.get('to') not in areas:
            continue
        quote = opening.get('sourceQuote') or ''
        authored = bool(quote and quote in source)
        origin = areas[opening['from']]
        destination = areas[opening['to']]
        image_backed = bool(origin.get('imageId') in images and origin.get('imageId') == destination.get('imageId'))
        ident = opening.get('objectId')
        options = [row for row in present.values() if row['kind'] == 'prop' and scene_prop_key(row) == kind]
        mentioned = [row for row in options if authored and _mentions_entity(quote, row)]
        if kind == 'window' and ident and ident not in present and ident not in registry and image_backed:
            from .space_prototype.space import identifier
            matching = [row for row in proposal['environment']
                        if row.get('id') == ident and row.get('objectId') in ('', ident, None)
                        and row.get('area') == opening['from'] and row.get('imageId') == origin['imageId']
                        and row.get('kind') == 'architecture' and scene_prop_key(row.get('label', '')) == 'window']
            if len(matching) == 1 and identifier(ident):
                row = matching[0]
                fixture = _registered_fixture(ident, row['label'], 'window', [0., 2.3, .85])
                plan['subjects'].append(fixture)
                present[ident] = fixture
                row['objectId'] = ident
                changes.append({'kind': 'image_window_identity_resolved', 'id': ident,
                                'basis': 'same_submitted_image_environment_id'})
        if not ident and len(mentioned or options) == 1 and (authored or image_backed):
            found = (mentioned or options)[0]
            opening['objectId'] = ident = found['id']
            changes.append({'kind': 'opening_bound', 'id': ident, 'sourceQuote': quote})
        if kind != 'window':
            continue
        visual_target = (
            requested_view or any(
                row.get('area') == destination['id'] and row.get('sourceQuote')
                and row['sourceQuote'] in source for row in (*proposal['shots'], *proposal['environment'])
            )
        )
        if (not ident and not options and (authored or image_backed)
                and (authored and re.search(r'창문|창밖|창\s*밖|\bwindow\b', quote, re.I) or image_backed)):
            ident = f"window_{opening['from']}_{opening['to']}"
            if ident not in present and not any(row['id'] == ident for row in proposal['environment']):
                fixture = _registered_fixture(ident, '창문', 'window', [0., 2.3, .85])
                opening['objectId'] = ident
                plan['subjects'].append(fixture)
                present[ident] = fixture
                changes.append({'kind': 'window_fixture_resolved', 'id': ident,
                                'basis': 'literal_source' if authored else 'submitted_image_proposal'})
        if (ident in present and scene_prop_key(present[ident]) == 'window'
                and not visual_target and image_backed and not authored
                and not any(row is not opening and destination['id'] in (row['from'], row['to'])
                            for row in proposal['openings'])
                and not any(row.get('area') == destination['id']
                            for row in (*proposal['shots'], *proposal['environment']))):
            opening['to'] = ''
            del areas[destination['id']]
            proposal['areas'].remove(destination)
            changes.append({'kind': 'image_window_without_authored_exterior', 'id': ident,
                            'unconfirmedExterior': destination['id']})
    return proposal, changes
