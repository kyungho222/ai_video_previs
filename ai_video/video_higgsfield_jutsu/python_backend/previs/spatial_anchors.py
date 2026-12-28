"""Resolve source-backed spatial anchors before calculating layout."""
from copy import deepcopy
import re
import math

from ..layout.prop_layout import default_prop_spec
from ..resources.scene_props import scene_prop_key
from ..scene.scene_execution_links import _mentions_entity


def place_objects_by_window(plan, source):
    from ..resources.scene_motion import _scene_rotate_xy
    from ..resources.scene_props import scene_local_prop_parts, scene_part_bounds
    from ..scene.scene_relations import source_has_coordinates
    from .space_prototype.space import footprint

    props = [row for row in plan['subjects'] if row['kind'] == 'prop']
    windows = [row for row in props if scene_prop_key(row) == 'window']
    if len(windows) != 1:
        return []
    window = windows[0]
    actors = [row for row in plan['subjects'] if row['kind'] == 'human']
    if not actors:
        return []
    center = [sum(a['position'][i] for a in actors)/len(actors) for i in (0, 1)]
    # Use the same indoor side as the opening compiler, which may fix an inferred window yaw.
    delta = [center[i]-window['position'][i] for i in (0, 1)]
    axis = int(abs(delta[1]) > abs(delta[0]))
    normal = [0., 0.]
    tangent = [0., 0.]
    normal[axis] = 1. if delta[axis] > 0 else -1.
    tangent[1-axis] = 1.

    def rect(item, position):
        low, high = scene_part_bounds(scene_local_prop_parts(item))
        corners = [_scene_rotate_xy([x*item['size'][0], y*item['size'][1], 0.], item['yaw'])
                   for x in (low[0], high[0]) for y in (low[1], high[1])]
        left, bottom = [min(point[i] for point in corners) for i in (0, 1)]
        right, top = [max(point[i] for point in corners) for i in (0, 1)]
        return footprint({'center': [position[0]+(left+right)/2, position[1]+(bottom+top)/2],
                          'size': [right-left, top-bottom, 1.]})

    changes = []
    near = re.compile(r'창가에\s*(?:놓|있는|둔)|창문\s*(?:옆|근처|가까이)|\b(?:by|beside|near)\s+(?:the\s+)?window\b', re.I)
    from ..scenario.sections import mask_dialogue

    placements_by_id = {}
    for clause in re.split(r'[.!?\n]+', mask_dialogue(source)):
        if not near.search(clause) or re.search(r'않|\b(?:not|never)\b', clause, re.I):
            continue
        mentioned = [row for row in props if row is not window and _mentions_entity(clause, row)]
        if len(mentioned) == 1:
            placements_by_id.setdefault(mentioned[0]['id'], clause.strip())
    for item in props:
        evidence = placements_by_id.get(item['id'])
        if (not evidence or item.get('geometryLocked')
                or source_has_coordinates(source, item['position'], source)
                or any(row.get('subject') == item['id'] and row.get('kind') in ('supported_by','on','inside')
                       for row in (plan.get('spatialContext') or {}).get('relations', ()))
                or re.search(r'공중|떠\s*있|매달|선반|창틀\s*위|\b(?:floating|hanging|shelf|sill)\b', evidence, re.I)
                or math.dist(item['position'][:2], window['position'][:2]) <= 1.25):
            continue
        others = [rect(other, other['position']) for other in props if other is not item and other is not window
                  and other['position'][2] <= .2 and other.get('geometryRole') != 'region']
        bounds = rect(item,[0.,0.])
        inset = max(abs(bounds[0]*normal[0])+abs(bounds[1]*normal[1]),
                    abs(bounds[2]*normal[0])+abs(bounds[3]*normal[1])) + .15
        radius = max(.55, min(1.2, window['size'][0]/2 + .3))
        candidates = [[window['position'][i]+normal[i]*depth+tangent[i]*side for i in (0, 1)] + [0.]
                      for depth in (inset, inset+.25) for side in (0., radius/2, -radius/2, radius, -radius)]
        options = []
        for position in candidates:
            box = rect(item,position)
            if any(box[0]<other[2]+.12 and box[2]>other[0]-.12 and box[1]<other[3]+.12
                   and box[3]>other[1]-.12 for other in others):
                continue
            options.append(position)
        if options:
            before = item['position'][:]
            approaches = [row for row in plan['tracks'] if row.get('target') in (item['id'], window['id'])
                          and row['action'] in ('walk', 'run', 'move')]
            distance = (approaches[0].get('motion') or {}).get('distance') if len(approaches) == 1 else None
            if len(approaches) == 1:
                from ..resources.scene_motion import sample_track

                move = approaches[0]
                origin = sample_track(plan, move['subject'], move['start'])['position']
                item['position'] = min(options, key=lambda point: (
                    abs((distance or 1.5) - math.dist(point[:2], origin[:2])),
                    math.dist(point[:2], window['position'][:2])))
            elif not approaches and len(actors) == 1 and any(
                    row.get('target') == item['id'] and row['action'] == 'reach' for row in plan['tracks']):
                from ..scene.scene_execution_audit import source_locomotion_events

                requested = list(source_locomotion_events(source, plan['subjects']))
                item['position'] = min(options, key=lambda point: (
                    bool(requested) and abs(1.5 - math.dist(point[:2], center)),
                    math.dist(point[:2], window['position'][:2])))
            else:
                item['position'] = min(options, key=lambda point: math.dist(point[:2], window['position'][:2]))
            changes.append({'kind':'source_window_object_placement','id':item['id'],'window':window['id'],
                            'axis':axis,'inward':normal[axis],'plane':window['position'][axis],
                            'before':before,'after':item['position'],'sourceQuote':evidence})
    return changes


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
    window_views = [row for row in source_coverage(source) if row['kind'] == 'window_view']
    requested_view = bool(window_views)
    interiors = [row for row in areas.values() if row['kind'] == 'interior']
    exteriors = [row for row in areas.values() if row['kind'] == 'exterior']
    windows = [row for row in present.values() if row['kind'] == 'prop' and scene_prop_key(row) == 'window']
    if (window_views and len(interiors) == len(exteriors) == len(windows) == 1
            and not any(row.get('kind') == 'window' for row in proposal['openings'])):
        quote = window_views[0]['quote']
        proposal['openings'].append({'kind':'window', 'from':interiors[0]['id'], 'to':exteriors[0]['id'],
                                     'objectId':windows[0]['id'], 'sourceQuote':quote})
        changes.append({'kind':'source_window_link_resolved', 'id':windows[0]['id'], 'sourceQuote':quote})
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
