"""Block a source-backed fridge-to-worktop preparation sequence."""
from copy import deepcopy
import math
import re

from .prop_layout import placement_basis
from .resources.scene_motion import face_camera_yaw
from .resources.scene_props import scene_geometry_base, scene_prop_key
from .scene_contract import SCENE_SCHEMA, action_channel
from .scene_relations import source_has_coordinates
from .scene_state import support_top

KITCHEN = re.compile(r'주방|부엌|\bkitchen\b', re.I)
PREPARE = re.compile(r'꺼내[^.!?\n]{0,75}(?:올려놓|올려\s*놓|놓고|놓는)|\btakes? .{1,65}\bout\b', re.I)
CUT = re.compile(r'손질|썰|자르|\b(?:slices?|chops?)\b', re.I)
PLATE = re.compile(r'접시.{0,15}담|\bplates?\b', re.I)


def _local_xy(anchor, x, y):
    angle = math.radians(anchor['yaw'])
    c, s = math.cos(angle), math.sin(angle)
    return [anchor['position'][0]+c*x-s*y, anchor['position'][1]+s*x+c*y]


def prepare_kitchen_layout(design, relations, request, generated):
    report = {'changes': [], 'issues': [], 'aiCalls': 0}
    if not KITCHEN.search(request):
        return design, relations, report
    result, links = deepcopy(design), deepcopy(relations)
    subjects, tracks = result['subjects'], result['tracks']
    actors = [row for row in subjects if row['kind'] == 'human']
    roles = {}
    for row in subjects:
        if row['kind'] == 'prop':
            roles.setdefault(scene_prop_key(row['label']), []).append(row)
    fixtures = {role: items[0] for role,items in roles.items() if len(items)==1}
    counter = fixtures.get('counter')
    if counter is None:
        return result, links, report
    locked = any(source_has_coordinates(request,row['position'],request) for row in subjects)
    if locked:
        return result, links, report
    handled = {row['prop'] for row in result.get('initialOwnership', [])}
    handled.update(track['subject'] for track in tracks if track['action']!='idle')
    linked = {row['subject'] for row in links}
    movable = set(generated) - linked - handled

    def put(obj, xy, z, yaw, reason):
        obj.update(position=[*xy,z],yaw=yaw)
        report['changes'].append({'id':obj['id'],'reason':reason})

    if counter['id'] in movable:
        basis = placement_basis(result)
        center = [basis['center']*r+basis['centerDepth']*d for r,d in zip(basis['right'],basis['depth'])]
        put(counter,center,0,0,'kitchen_worktop')
    width, depth, _ = counter['size']
    for kind, side in (('fridge',-1),('sink',1),('cabinet',1)):
        obj = fixtures.get(kind)
        if obj and obj['id'] in movable:
            span = width/2 + obj['size'][0]/2 + (.92 if kind=='fridge' else .12)
            if kind=='cabinet':
                span += (fixtures.get('sink') or {'size':[1,0,0]})['size'][0]+.15
            put(obj,_local_xy(counter,side*span,0),counter['position'][2],counter['yaw'],'kitchen_zone_fixture')

    def support(obj, surface, x, y):
        put(obj,_local_xy(surface,x,y),support_top(surface)-scene_geometry_base(obj),
            surface['yaw'],'kitchen_surface_contact')
        links.append({'subject':obj['id'],'target':surface['id'],'kind':'supported_by',
                      'scope':'initial','referenceFrame':'world','evidence':request})

    for kind,x,y in (
        ('cutting_board',-.02,.21),('knife',.14,.20),('plate',.19,.26),
        ('pot_can',-.30,-.23),('pan',.26,-.24),
    ):
        obj = fixtures.get(kind)
        if obj and obj['id'] in movable:
            support(obj,counter,x*width,y*depth)
    if not all(pattern.search(request) for pattern in (PREPARE,CUT,PLATE)):
        return result,links,report
    needed = ('fridge','cutting_board','knife','plate','ingredient')
    if len(actors)!=1 or any(key not in fixtures for key in needed):
        report['issues'].append({'kind':'kitchen_prep_reference_unresolved'})
        return result,links,report
    fridge,board,knife,plate,food = (fixtures[key] for key in needed)
    actor = actors[0]
    ident = actor['id']
    duration = result['scenes'][-1]['end']
    if (duration<6 or len(tracks)+12>SCENE_SCHEMA['properties']['tracks']['maxItems']
            or re.search(r'\d(?:\.\d+)?\s*초\s*(?:부터|까지|에)|\d\s*[~–-]\s*\d',request)
            or actor.get('initialState') or ident in linked or handled
            or any(t['subject']==ident and t['action']!='idle' for t in tracks)
            or any(r['subject']==food['id'] and (r['target']!=fridge['id'] or r['kind'] not in ('inside','supported_by'))
                   for r in links)):
        report['issues'].append({'kind':'kitchen_prep_timeline_not_inferred'})
        return result,links,report

    # Opening pose and work pose use the appliance's front rather than a scene axis.
    links[:] = [r for r in links if r['subject']!=food['id']]
    support(food,fridge,fridge['size'][0]*.26,fridge['size'][1]*.36)
    report['storage'] = {'ingredient':food['id'],'container':fridge['id'],'initialLocation':'interior_shelf'}
    start = [*_local_xy(fridge,fridge['size'][0]*.60,fridge['size'][1]/2+.40),actor['position'][2]]
    work = [*_local_xy(counter,width*.07,depth/2+.32),actor['position'][2]]
    open_yaw = face_camera_yaw(start,food['position'],actor['yaw'])
    work_yaw = face_camera_yaw(work,counter['position'],actor['yaw'])
    put(actor,start[:2],start[2],open_yaw,'kitchen_cook_start')

    def add(action, a, b, target=None, *, at_work=False, **kwargs):
        tracks.append({'subject':ident,'action':action,'channel':action_channel(action), 'target':target,
                       'position':work[:] if at_work else start[:], 'yaw':work_yaw if at_work else open_yaw,
                       'start':round(a*duration,6),'end':round(b*duration,6), **kwargs})

    add('open_door',0,.14,fridge['id'],hand='right')
    add('bend',.14,.25)
    add('hold',.14,.44,food['id'],hand='left',ownership='keep')
    add('walk',.25,.44,at_work=True)
    add('bend',.44,.56,at_work=True)
    add('hold',.44,.56,food['id'],at_work=True,hand='left',ownership='release',releaseTarget=board['id'])
    add('hold',.57,.66,knife['id'],at_work=True,hand='right',ownership='keep')
    add('chop',.66,.81,knife['id'],at_work=True,hand='right',interactionTarget=food['id'])
    add('hold',.81,.88,knife['id'],at_work=True,hand='right',ownership='release',releaseTarget=counter['id'])
    add('bend',.88,.98,at_work=True)
    add('hold',.88,.94,food['id'],at_work=True,hand='left',ownership='keep')
    add('hold',.94,.978,food['id'],at_work=True,hand='left',ownership='release',releaseTarget=plate['id'])
    tracks.sort(key=lambda row: row['start'])
    report['changes'].append({'id':food['id'],'reason':'kitchen_retrieve_prepare_plate'})
    return result,links,report
