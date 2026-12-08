"""Source-backed shelving, aisle travel and checkout using shared grip logic."""
from copy import deepcopy
import math
import re

from .prop_layout import default_prop_spec, placement_basis
from .resources.scene_motion import face_camera_yaw
from .resources.scene_props import CATALOG, scene_geometry_base, scene_prop_key
from .scene_contract import SCENE_SCHEMA, action_channel
from .scene_relations import source_has_coordinates
from .scene_state import support_top

STORE = re.compile(r'편의점|\bconvenience\s+store\b', re.I)
AISLE = re.compile(r'(?:진열대|선반)\s*(?:사이|사잇길)|\b(?:between|down the)\s+(?:shelves|aisles?)\b', re.I)
RETRIEVE = re.compile(r'꺼내|꺼낸|\b(?:take|takes|remove|get)\b.{1,50}\b(?:from|out of)\b', re.I)
CHECKOUT = re.compile(r'계산대|\bcheckout\b', re.I)
HANDOVER = re.compile(r'건네|건넨|전달|\b(?:hands?|passes?)\b', re.I)
CUSTOMER = re.compile(r'손님|고객|\b(?:customer|shopper)\b', re.I)
CASHIER = re.compile(r'직원|점원|계산원|\b(?:cashier|clerk|employee)\b', re.I)


def _xy(anchor, x, y):
    angle = math.radians(anchor['yaw'])
    cos, sin = math.cos(angle), math.sin(angle)
    return [anchor['position'][0]+cos*x-sin*y, anchor['position'][1]+sin*x+cos*y]


def prepare_store_layout(design, relations, request, generated):
    report = {'changes': [], 'issues': [], 'aiCalls': 0}
    if not STORE.search(request):
        return design, relations, report
    if any(source_has_coordinates(request,s['position'],request) for s in design['subjects']):
        return design, relations, report
    result, links = deepcopy(design), deepcopy(relations)
    subjects, tracks = result['subjects'], result['tracks']
    actors = [s for s in subjects if s['kind']=='human']
    linked = {row['subject'] for row in links}
    occupied = {row['id'] for row in subjects}
    moving = {t['subject'] for t in tracks if t['action']!='idle'}
    held = {row['prop'] for row in result.get('initialOwnership', [])}
    movable = set(generated) - linked - moving - held

    def named(*kinds):
        return [s for s in subjects if s['kind']=='prop' and scene_prop_key(s['label']) in kinds]

    def unique(rows):
        return rows[0] if len(rows)==1 else None

    def create(role):
        if len(subjects)>=SCENE_SCHEMA['properties']['subjects']['maxItems']:
            return None
        n = 1
        while f'store_{role}_{n}' in occupied:
            n += 1
        ident = f'store_{role}_{n}'
        size,color=default_prop_spec(role)
        obj={'id':ident,'label':f'{CATALOG[role][0][0]} {n}','kind':'prop','shape':'box',
             'size':size,'color':color,'position':[0,0,0],'yaw':0}
        subjects.append(obj)
        occupied.add(ident)
        movable.add(ident)
        return obj

    def place(obj, position, yaw, reason):
        obj.update(position=position,yaw=yaw)
        report['changes'].append({'id':obj['id'],'reason':reason,'position':position})

    def support(obj, surface, x, y):
        place(obj,[*_xy(surface,x,y),support_top(surface)-scene_geometry_base(obj)],
              surface['yaw'],'store_supported_stock')
        links.append({'subject':obj['id'],'target':surface['id'],'kind':'supported_by',
                      'scope':'initial','referenceFrame':'world','evidence':request})

    basis=placement_basis(result)
    center=[basis['center']*r+basis['centerDepth']*d for r,d in zip(basis['right'],basis['depth'])]
    origin={'position':[*center,0],'yaw':0}
    shelves=named('retail_shelf')
    if AISLE.search(request) and len(shelves)<2:
        plain=[s for s in named('shelf') if s['id'] in movable]
        while len(shelves)<2:
            if plain:
                obj=plain.pop(0)
                size,color=default_prop_spec('retail_shelf')
                obj.update(label=f'진열대 {len(shelves)+1}',size=size,color=color)
            else:
                obj=create('retail_shelf')
            if obj is None:
                break
            shelves.append(obj)
    for obj,x in zip(shelves,(-.92,.92)):
        if obj['id'] in movable:
            place(obj,[*_xy(origin,x,0),0],90,'store_aisle_edge')

    fridge=unique(named('fridge'))
    counter=unique(named('counter'))
    if fridge and fridge['id'] in movable:
        place(fridge,[*_xy(origin,-1.58,1.56),0],0,'store_refrigerated_display')
    if counter and counter['id'] in movable:
        counter['size']=[1.48,.52,counter['size'][2]]
        place(counter,[*_xy(origin,2.42,1.74),0],0,'store_checkout')
    if counter:
        for role,x,y in (('pos_terminal',-.40,0),('barcode_scanner',.43,-.03)):
            obj=unique(named(role))
            if obj and obj['id'] in movable:
                support(obj,counter,x,y)
    basket=unique(named('basket'))
    if basket and basket['id'] in movable:
        place(basket,[*_xy(origin,-1.75,-1.18),0],0,'store_basket_station')

    products=named('retail_product')
    if products and shelves:
        count=len(shelves)*(2 if AISLE.search(request) else 1)
        while len(products)<count:
            obj=create('retail_product')
            if obj is None:
                break
            products.append(obj)
        for index,item in enumerate(products):
            if item['id'] not in movable:
                continue
            shelf=shelves[index % len(shelves)]
            slot=index//len(shelves)
            if slot>=3:
                break
            item['color']=[[.78,.30,.18],[.25,.60,.72],[.78,.67,.24]][slot]
            support(item,shelf,(slot-1)*shelf['size'][0]*.24,0)
    if not all(p.search(request) for p in (AISLE, RETRIEVE, CHECKOUT, HANDOVER)):
        return result, links, report
    guest=unique([s for s in actors if CUSTOMER.search(s['label'])])
    clerk=unique([s for s in actors if CASHIER.search(s['label'])])
    drinks=named('drink','bottle')
    drink=unique(drinks)
    if not guest or not clerk or guest is clerk or not fridge or not counter or not drink or len(shelves)!=2:
        report['issues'].append({'kind':'store_checkout_reference_unresolved'})
        return result,links,report
    duration=result['scenes'][-1]['end']
    if (duration<6 or len(tracks)+9>SCENE_SCHEMA['properties']['tracks']['maxItems']
            or re.search(r'\d(?:\.\d+)?\s*초\s*(?:부터|까지|에)|\d\s*[~–-]\s*\d',request)
            or drink['id'] in held | moving
            or any(s['id'] in linked | moving or s.get('initialState') for s in (guest,clerk))
            or any(r['subject']==drink['id'] and (r['target']!=fridge['id'] or r['kind'] not in ('inside','supported_by'))
                   for r in links)):
        report['issues'].append({'kind':'store_checkout_timeline_not_inferred'})
        return result,links,report

    links[:] = [r for r in links if r['subject']!=drink['id']]
    support(drink,fridge,fridge['size'][0]*.26,fridge['size'][1]*.36)
    registered_shelves=all(obj['id'] in movable for obj in shelves)
    if registered_shelves:
        start=[*_xy(origin,0,-1.24),guest['position'][2]]
        aisle_exit=[*_xy(origin,0,1.36),start[2]]
    else:
        start=guest['position'][:]
        aisle_exit=[sum(s['position'][i] for s in shelves)/2 for i in range(2)]+[start[2]]
    retrieve=[*_xy(fridge,fridge['size'][0]*.60,fridge['size'][1]/2+.40),start[2]]
    checkout=[*_xy(counter,.03,counter['size'][1]/2+.51),start[2]]
    staff=[*_xy(counter,-.05,-counter['size'][1]/2-.27),clerk['position'][2]]
    pick_yaw=face_camera_yaw(retrieve,drink['position'],guest['yaw'])
    start_yaw=face_camera_yaw(start,aisle_exit,guest['yaw'])
    hand_yaw=face_camera_yaw(checkout,staff,guest['yaw'])
    clerk_yaw=face_camera_yaw(staff,checkout,clerk['yaw'])
    place(guest,start,start_yaw,'store_customer_start')
    place(clerk,staff,clerk_yaw,'store_cashier_at_checkout')

    def add(actor, action, a,b, pos,yaw,target=None,**extra):
        tracks.append({'subject':actor['id'],'action':action,'channel':action_channel(action,extra.get('bodyPart')),'target':target,
                       'start':round(duration*a,6),'end':round(duration*b,6),
                       'position':pos[:],'yaw':yaw,**extra})

    add(guest,'walk',0,.19,aisle_exit,start_yaw)
    add(guest,'turn',.025,.11,start,start_yaw,shelves[0]['id'],bodyPart='head',tracking='once')
    add(guest,'walk',.19,.33,retrieve,pick_yaw)
    add(guest,'open_door',.33,.46,retrieve,pick_yaw,fridge['id'],hand='right')
    add(guest,'bend',.46,.58,retrieve,pick_yaw)
    add(guest,'hold',.46,.58,retrieve,pick_yaw,drink['id'],hand='left',ownership='keep')
    add(guest,'walk',.58,.81,checkout,hand_yaw)
    add(guest,'hold',.81,.97,checkout,hand_yaw,drink['id'],hand='left',ownership='keep')
    add(clerk,'hold',.82,.98,staff,clerk_yaw,drink['id'],hand='right',ownership='transfer')
    tracks.sort(key=lambda t:t['start'])
    report['changes'].append({'id':drink['id'],'source':fridge['id'],'receiver':clerk['id'],
                              'reason':'store_select_carry_transfer'})
    return result,links,report
