"""Move only unconstrained secondary backdrop geometry out of primary motion envelopes."""
from copy import deepcopy
import math
import re
from ..layout.prop_layout import placement_basis
from ..resources.scene_props import CATALOG, scene_prop_parts, scene_prop_key, scene_local_prop_parts
from ..resources.scene_visibility_policy import scene_visibility_roles
from .scene_source_patterns import REAR_WALL_SOURCE


def _bounds(subject):
    parts=scene_local_prop_parts(subject) if subject.get('kind')=='prop' else None
    if subject.get('kind')!='prop':
        parts=[('box',(0,0,.97),(.8,.65,1.94),1)]
    parts=parts or [('box',(0,0,.5),(1,1,1),1)]
    angle=math.radians(subject.get('yaw',0)); c,s=math.cos(angle),math.sin(angle)
    points=[]
    for _,pos,size,_ in parts:
        for a in (-.5,.5):
            for b in (-.5,.5):
                for z in (-.5,.5):
                    x,y=(pos[0]+a*size[0])*subject['size'][0],(pos[1]+b*size[1])*subject['size'][1]
                    points.append([subject['position'][0]+c*x-s*y,subject['position'][1]+s*x+c*y,
                                   subject['position'][2]+(pos[2]+z*size[2])*subject['size'][2]])
    return [min(p[i] for p in points) for i in range(3)],[max(p[i] for p in points) for i in range(3)]


def _mount_intruding_panels(result, relations, overlap, request):
    # Only repair an unambiguous interior with an existing wall. Authored
    # dimensions and fixtures split across multiple walls retain their layout.
    if not request or re.search(r'좌표|높이|공중|매달|통유리|바닥부터|\b(?:coordinates?|height|suspend\w*|floor.to.ceiling)\b', request, re.I):
        return []
    props = [obj for obj in result['subjects'] if obj['kind'] == 'prop']
    walls = [obj for obj in props if scene_prop_key(obj.get('label')) == 'wall']
    actors = [obj for obj in result['subjects'] if obj['kind'] != 'prop']
    if len(walls) != 1 or not actors:
        return []
    wall = walls[0]
    angle = math.radians(wall.get('yaw', 0))
    tangent = (math.cos(angle), math.sin(angle))
    normal = (-tangent[1], tangent[0])
    wx, wy, wz = wall['position']
    actor_bounds = [_bounds(actor) for actor in actors]
    def wall_depth(position):
        return (position[0] - wx) * normal[0] + (position[1] - wy) * normal[1]

    actor_depths = [wall_depth(actor['position']) for actor in actors]
    sign = -1 if sum(actor_depths) < 0 else 1
    rear_wall = bool(REAR_WALL_SOURCE.search(request))
    moving = {t['subject'] for t in result.get('tracks', [])}
    changes = []
    for obj in props:
        ident = obj['id']
        if (scene_prop_key(obj.get('label')) not in ('window', 'blackboard')
                or obj.get('geometryLocked') or ident in moving):
            continue
        links = [r for r in relations if r.get('subject') == ident]
        in_foreground = rear_wall and sign * wall_depth(obj['position']) >= min(
            sign * distance for distance in actor_depths) - .1
        if not in_foreground and not any(overlap(_bounds(obj), bounds) for bounds in actor_bounds):
            continue
        if any(r.get('target') != wall['id'] or r.get('kind') not in ('inside', 'attached_to')
               for r in links):
            continue
        if any(t.get('target') == ident and t.get('action') in ('hold', 'reach', 'push', 'pull')
               for t in result.get('tracks', [])):
            continue
        half_span = (wall['size'][0] - obj['size'][0]) / 2
        if half_span < 0:
            continue
        before = obj['position'][:]
        yaw = wall.get('yaw', 0)
        lateral = (before[0] - wx) * tangent[0] + (before[1] - wy) * tangent[1]
        lateral = max(-half_span, min(half_span, lateral))
        offset = sign * (.12 * wall['size'][1] + .1 * obj['size'][1] + .04)
        after = [wx + lateral * tangent[0] + offset * normal[0],
                 wy + lateral * tangent[1] + offset * normal[1], max(before[2], wz)]
        candidate = {**obj, 'position': after, 'yaw': yaw}
        if any(overlap(_bounds(candidate), bounds) for bounds in actor_bounds):
            continue
        obj.update(position=after, yaw=yaw)
        changes.append({'id': ident, 'before': before, 'after': after,
                        'supportId': wall['id'], 'reason': 'mount_panel_clear_of_actor'})
    return changes


def prevent_background_intrusions(design, relations, *, request=None):
    result=deepcopy(design); roles=scene_visibility_roles(result)
    protected=set(roles['primary']); occupied=[]; changes=[]; warnings=[]
    for subject in result['subjects']:
        if subject['id'] not in protected:
            continue
        points=[subject['position']]+[t['position'] for t in result.get('tracks',[]) if t['subject']==subject['id']
            and (t.get('channel') in ('movement','posture') or 'channel' not in t)]
        bounds=[_bounds({**subject,'position':p}) for p in points]
        bounds_union = ([min(b[0][i] for b in bounds) for i in range(3)],
                        [max(b[1][i] for b in bounds) for i in range(3)])
        occupied.append((subject, bounds_union))
    constrained=set(roles['placementProtected'])
    constrained.update(r.get('subject') for r in relations)
    constrained.update(r.get('target') for r in relations)
    depth = placement_basis(result)['depth']
    rear_described = bool(request and REAR_WALL_SOURCE.search(request)
                          and not re.search(r'좌표|\bcoordinates?\b', request, re.I))
    wall_ids = {obj['id'] for obj in result['subjects']
                if obj['kind'] == 'prop' and scene_prop_key(obj.get('label')) == 'wall'}
    def overlap(a,b):
        return all(a[0][i]<b[1][i]+.1 and b[0][i]<a[1][i]+.1 for i in range(3))
    def depth_limits(bounds):
        low,high=bounds
        values=[x*depth[0]+y*depth[1] for x in (low[0],high[0]) for y in (low[1],high[1])]
        return min(values),max(values)
    for obj in result['subjects']:
        if obj['id'] not in roles['secondary'] or not occupied:
            continue
        parts=scene_prop_parts(obj.get('label'))
        if not any(parts==CATALOG[key][1] for key in ('wall','curtain','graffiti','neon','truss')):
            continue
        # Wall fixtures may touch a wall. Treat performers and independent
        # props as obstacles without repelling its own window or blackboard.
        obstacles = [bounds for subject, bounds in occupied
                     if parts != CATALOG['wall'][1]
                     or subject['kind'] != 'prop'
                     or scene_prop_key(subject.get('label')) not in ('window', 'blackboard')]
        bounds=_bounds(obj)
        if not any(overlap(bounds,b) for b in obstacles):
            continue
        ident = obj['id']
        links = [r for r in relations if ident in (r.get('subject'), r.get('target'))]
        can_clear_rear_wall = (rear_described and wall_ids == {ident} and not obj.get('geometryLocked')
                               and all((r.get('target') == ident and r.get('kind') in ('in_front_of', 'inside', 'attached_to'))
                                       or (r.get('subject') == ident and r.get('kind') == 'behind') for r in links))
        if ((ident in constrained and not can_clear_rear_wall)
                or any(t['subject'] == ident for t in result.get('tracks', []))):
            warnings.append({'id':obj['id'],'reason':'background_intrusion_with_authored_constraint'})
            continue
        delta=min(depth_limits(b)[0] for b in obstacles)-.5-depth_limits(bounds)[1]
        before=obj['position'][:]
        after=[before[0]+delta*depth[0],before[1]+delta*depth[1],before[2]]
        candidate={**obj,'position':after}
        if abs(delta)>20 or any(abs(v)>50 for v in after) or any(overlap(_bounds(candidate),b) for b in obstacles):
            warnings.append({'id':obj['id'],'reason':'background_intrusion_exceeds_correction_bounds'})
            continue
        obj['position']=after
        changes.append({'id':obj['id'],'before':before,'after':after,'reason':'secondary_background_clear_primary_envelope'})
    changes.extend(_mount_intruding_panels(result, relations, overlap, request))
    return result,{'roles':roles,'changes':changes,'warnings':warnings,'aiCalls':0}
