"""Recover explicit planar support geometry without asking an AI to redesign it."""
from copy import deepcopy
import math
import re

from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.scene_props import CATALOG, scene_prop_parts


def repair_environment_supports(design):
    value = deepcopy(design)
    report = {'changes': [], 'unresolved': [], 'aiCalls': 0}
    spatial = value.get('spatialPlan')
    if not isinstance(spatial, dict):
        return value, report
    subjects = value.get('subjects', [])
    if not isinstance(subjects, list):
        return value, report
    def rows(items):
        return [r for r in items if isinstance(r, dict)] if isinstance(items, list) else []
    objects = {s['id']: s for s in subjects if isinstance(s, dict) and isinstance(s.get('id'), str)}
    paths = {p['id']: p for p in rows(spatial.get('paths')) if isinstance(p.get('id'), str)}
    motions = rows(spatial.get('motions'))
    finite = lambda n: type(n) in (int, float) and math.isfinite(n)
    environments = rows(spatial.get('environments'))
    for env in environments:
        bound = [m for m in motions if isinstance(m, dict)
                 and isinstance(m.get('pathId'), str)
                 and isinstance(paths.get(m.get('pathId')), dict)
                 and paths[m['pathId']].get('environmentId') == env.get('id')]
        cars = [m['objectId'] for m in bound if isinstance(m.get('objectId'), str) and m['objectId'] in objects
                and objects[m['objectId']].get('kind') == 'prop'
                and scene_prop_parts(objects[m['objectId']].get('label')) == CATALOG['car'][1]]
        owner = env.get('objectId')
        # A moving car cannot also be its own static ground. Other authored
        # supports remain untouched; a car riding a platform is not this case.
        if isinstance(owner, str) and owner in objects and owner not in cars:
            continue
        routes = [p for p in paths.values() if p.get('environmentId') == env.get('id')]
        points = [p for route in routes for p in (route.get('points') if isinstance(route.get('points'), list) else [])]
        width, height = env.get('width'), env.get('surfaceZ')
        # A static ground plane needs no movement route. Its bounded extent is
        # recoverable from existing object/action coordinates, never a guessed
        # elevated platform or an invented terrain shape.
        if (not routes and env.get('kind')=='plane' and height==0
                and finite(width) and .05<=width<=20 and len(subjects)<24
                and sum(e.get('objectId')==owner for e in environments)==1):
            bounds=[]
            for obj in objects.values():
                position,size=obj.get('position'),obj.get('size')
                if (not isinstance(position,list) or not isinstance(size,list) or len(position)!=3 or len(size)!=3
                        or not all(finite(n) for n in position+size) or not all(n>0 for n in size)):
                    continue
                radius=math.hypot(*size[:2])/2
                locations=[position]+[t.get('position') for t in rows(value.get('tracks')) if t.get('subject')==obj['id']]
                locations.extend(a.get('position') for b in rows(value.get('beats')) for a in rows(b.get('actions')) if a.get('subject')==obj['id'])
                for p in locations:
                    if isinstance(p,list) and len(p)==3 and all(finite(n) for n in p):
                        bounds.append(([p[i]-radius for i in (0,1)],[p[i]+radius for i in (0,1)]))
            if bounds:
                low=[min(b[0][i] for b in bounds) for i in (0,1)]
                high=[max(b[1][i] for b in bounds) for i in (0,1)]
                extent=[max(width,high[i]-low[i]+.5) for i in (0,1)]
                center=[(low[i]+high[i])/2 for i in (0,1)]
                if max(extent)<=20 and all(abs(n)<=50 for n in center):
                    stem='surface_'+re.sub('[^A-Za-z0-9_]','_',str(env.get('id','ground')))[:32]
                    identifier,suffix=stem,1
                    while identifier in objects:
                        identifier=f'{stem}_{suffix}';suffix+=1
                    surface=dict(id=identifier,label='floor',kind='prop',shape='box',color=[.12,.12,.12],
                        size=extent+[.005],position=center+[0],yaw=0)
                    subjects.append(surface);objects[identifier]=surface
                    env['objectId']=identifier
                    report['changes'].append(dict(environmentId=env.get('id'),before=owner,after=identifier,
                        reason='missing_static_ground_support',bounds=[low,high]))
                    continue
        reason = None
        if isinstance(owner, str) and sum(e.get('objectId') == owner for e in environments) > 1:
            reason = 'environment_support_identity_ambiguous'
        elif len(subjects) >= 24:
            reason = 'environment_support_subject_limit'
        elif (env.get('kind') not in ('plane', 'corridor') or not finite(width) or not .05 <= width <= 100
              or not finite(height) or not 0 <= height <= 50 or len(points) < 2
              or any(not isinstance(p, list) or len(p) != 3 or not all(finite(n) and abs(n) <= 100 for n in p)
                     or abs(p[2]-height) > 1e-6 for p in points)):
            reason = 'environment_support_geometry_unconfirmed'
        if reason:
            report['unresolved'].append({'environmentId': env.get('id'), 'objectId': owner, 'reason': reason})
            continue
        stem = 'surface_' + re.sub('[^A-Za-z0-9_]', '_', str(env.get('id', 'road')))[:32]
        identifier, suffix = stem, 1
        while identifier in objects:
            identifier = f'{stem}_{suffix}'
            suffix += 1
        thickness = min(.02, height) if height > 0 else .005
        surface = {'id': identifier, 'label': 'asphalt road' if cars else 'environment support', 'kind': 'prop', 'shape': 'box',
                   'color': [.12, .12, .12],
                   'size': [min(20., width), min(20., max(width, max(p[1] for p in points)-min(p[1] for p in points))), thickness],
                   'position': [max(-50., min(50., points[0][0])), max(-50., min(50., points[0][1])), max(0., height-thickness)],
                   'yaw': 0}
        subjects.append(surface)
        objects[identifier] = surface
        # Pad the support, never the actor path. Endpoint roots need room for
        # their full footprint, including local limb motion.
        margin = max(width / 2, max((max(objects[m['objectId']]['size'][:2])
            for m in bound if isinstance(m.get('objectId'), str) and m['objectId'] in objects
            and isinstance(objects[m['objectId']].get('size'), list)
            and len(objects[m['objectId']]['size']) == 3
            and all(finite(n) and n > 0 for n in objects[m['objectId']]['size'])), default=1))
        drawing = []
        for route in routes:
            line = deepcopy(route['points'])
            if len(line) < 2:
                continue
            for end, candidates in ((0, line[1:]), (-1, list(reversed(line[:-1])))):
                anchor = line[end]
                neighbor = next((p for p in candidates if math.dist(anchor[:2], p[:2]) > 1e-9), None)
                if neighbor is None:
                    continue
                length = math.dist(anchor[:2], neighbor[:2])
                extra = [anchor[i] + (anchor[i]-neighbor[i])*margin/length for i in (0,1)] + [height]
                if end == 0:
                    line.insert(0, extra)
                else:
                    line.append(extra)
            drawing.append(line)
        env.update(objectId=identifier, kind='corridor', centerlines=drawing)
        report['changes'].append({'environmentId': env.get('id'), 'before': owner, 'after': identifier,
                                  'reason': 'separate_vehicle_environment_support' if cars else 'missing_environment_support', 'vehicles': cars})
    return value, report
