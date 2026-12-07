"""Small, bounded blocking models, expressed in each entity's local unit box."""
import re


def scene_seat_xy(support, desired, shared=False):
    """Shared seating preserves authored offsets inside the rotated seat surface."""
    if not shared:return support['position'][:2]
    import math
    angle=math.radians(support['yaw']);c,s=math.cos(angle),math.sin(angle)
    dx,dy=desired[0]-support['position'][0],desired[1]-support['position'][1]
    local=[c*dx+s*dy,-s*dx+c*dy]
    low,high=scene_support_bounds(support)
    local=[max(low[i]*support['size'][i],min(high[i]*support['size'][i],local[i])) for i in range(2)]
    return [support['position'][0]+c*local[0]-s*local[1],support['position'][1]+s*local[0]+c*local[1]]


def _p(shape, pos, size, shade=1):
    return (shape, pos, size, shade)


def _box(pos, size, shade=1):
    return _p('box', pos, size, shade)


def _sphere(pos, size, shade=1):
    return _p('sphere', pos, size, shade)


def _cyl(pos, size, shade=1):
    return _p('cylinder', pos, size, shade)


def _legs(z=.35):
    return [_box((x, y, z / 2), (.09, .09, z), .75) for x in (-.4, .4) for y in (-.35, .35)]


def _wheels():
    return [_sphere((x, y, .20), (.12, .28, .28), .35) for x in (-.38, .38) for y in (-.36, .36)]


CATALOG = {
    'blackboard': (('칠판','blackboard','whiteboard','chalkboard'), [
        _box((0,0,.5),(1,.12,1)), _box((0,.08,.5),(.94,.04,.9),.8),
        _box((0,.13,.04),(1,.22,.06),1.2)]),
    'table': (('테이블','식탁','책상','table','desk'), [_box((0,0,.78),(1,1,.12))]+_legs(.72)),
    'chair': (('의자','chair'), [_box((0,0,.48),(.9,.85,.12)), _box((0,-.38,.74),(.9,.1,.52))]+_legs(.42)),
    'sofa': (('소파','쇼파','sofa','couch'), [_box((0,0,.31),(1,.9,.5)),_box((0,-.4,.72),(1,.18,.55),.85),_box((-.45,0,.55),(.1,.9,.4),.85),_box((.45,0,.55),(.1,.9,.4),.85)]),
    'bed': (('침대','bed'), [_box((0,0,.3),(1,1,.35)),_box((0,-.43,.65),(1,.14,.65),.8),_box((0,-.24,.52),(.6,.25,.12),1.15)]),
    'shelf': (('선반','책장','shelf','shelves','bookcase'), [_box((x,0,.5),(.08,.7,1)) for x in (-.46,.46)]+[_box((0,0,z),(1,.7,.07),.8) for z in (.08,.38,.68,.95)]),
    'door': (('문','door'), [_box((0,0,.5),(1,.15,1)),_sphere((.36,.1,.48),(.08,.08,.08),1.4)]),
    'window': (('창문','window'), [_box((x,0,.5),(.08,.16,1)) for x in (-.46,.46)]+[_box((0,0,z),(1,.16,.08)) for z in (.04,.5,.96)]+[_box((0,0,.5),(.06,.1,1))]),
    'stairs': (('계단','stairs','staircase','steps'), [_box((0,-.4+i*.2,(i+1)*.1),(1,.2,(i+1)*.2)) for i in range(5)]),
    'wall': (('벽','wall'), [_box((0,0,.5),(1,.22,1)),_box((0,-.12,.08),(1,.04,.12),.8)]),
    'tree': (('나무','트리','tree'), [_cyl((0,0,.35),(.18,.18,.7),.55),_sphere((0,0,.78),(.9,.9,.45),1.1),_sphere((-.2,.05,.72),(.55,.6,.36))]),
    'flower': (('꽃','flower'), [_cyl((0,0,.35),(.07,.07,.7),.65),_sphere((0,0,.8),(.22,.22,.18),1.3)]+[_sphere((x,y,.8),(.28,.28,.15)) for x,y in ((-.22,0),(.22,0),(0,-.22),(0,.22))]),
    'rock': (('바위','돌','rock','boulder','stone'), [_sphere((0,0,.38),(1,.8,.7)),_sphere((.25,.1,.5),(.45,.45,.5),.85)]),
    'pot': (('화분','flowerpot','plant pot','plantpot'), [_cyl((0,0,.22),(.65,.65,.44),.75),_cyl((0,0,.62),(.08,.08,.45),.7),_sphere((0,0,.8),(.8,.8,.4),1.1)]),
    'cup': (('컵','머그','cup','mug'), [_cyl((0,0,.4),(.72,.72,.8)),_box((.43,0,.52),(.14,.18,.35),.8),_box((.34,0,.67),(.23,.18,.08),.8)]),
    'bottle': (('병','bottle'), [_cyl((0,0,.38),(.65,.65,.76)),_cyl((0,0,.82),(.25,.25,.2),.85),_cyl((0,0,.96),(.29,.29,.08),.65)]),
    'book': (('책','book'), [_box((0,0,.5),(1,.75,.82)),_box((0,0,.91),(1,.8,.08),.7),_box((-.47,0,.5),(.07,.8,.9),.7)]),
    'box': (('상자','박스','box','package'), [_box((0,0,.45),(1,1,.9)),_box((0,0,.93),(1.02,1.02,.1),.8)]),
    'bag': (('가방','bag','handbag'), [_box((0,0,.4),(.9,.4,.8)),_box((-.25,0,.88),(.08,.12,.25),.7),_box((.25,0,.88),(.08,.12,.25),.7),_box((0,0,.99),(.55,.12,.08),.7)]),
    'phone': (('휴대전화','휴대폰','스마트폰','핸드폰','phone','smartphone'), [_box((0,0,.5),(.65,.12,1)),_box((0,-.07,.53),(.53,.02,.75),.35)]),
    'monitor': (('모니터','monitor'), [_box((0,0,.65),(1,.12,.65)),_box((0,0,.25),(.1,.12,.3),.7),_box((0,0,.07),(.5,.4,.1),.7)]),
    'display': (('스크린','화면판','전광판','그래프','screen','display panel','graph','chart'), [
        _box((0,0,.5),(1,.12,1),.55), _box((0,.075,.5),(.93,.03,.90),1.1)]),
    'laptop': (('노트북','laptop'), [_box((0,0,.15),(1,.9,.12)),_box((0,-.4,.55),(1,.1,.8)),_box((0,-.34,.58),(.85,.02,.65),.35)]),
    'camera': (('카메라','camera'), [_box((0,0,.5),(1,.65,.6)),_cyl((0,-.4,.5),(.4,.4,.3),.45),_box((.25,0,.86),(.25,.3,.12),.75)]),
    'plate': (('접시','plate'), [_cyl((0,0,.1),(1,1,.18)),_cyl((0,0,.19),(.7,.7,.04),.85)]),
    'bowl': (('그릇','bowl'), [_cyl((0,0,.32),(.85,.85,.55)),_cyl((0,0,.62),(1,1,.1),.8)]),
    'food': (('음식','food','meal'), [_box((0,0,.08),(1,1,.12),.8),_sphere((0,0,.35),(.7,.7,.55),1.15)]),
    'drink': (('음료','drink','beverage'), [_cyl((0,0,.4),(.65,.65,.8)),_cyl((0,0,.82),(.7,.7,.08),.8),_cyl((.15,0,.92),(.05,.05,.16),1.3)]),
    'bench': (('벤치','bench'), [_box((0,0,.48),(1,.55,.1)),_box((0,-.24,.75),(1,.1,.45))]+_legs(.43)),
    'streetlight': (('가로등','streetlight','street lamp'), [_cyl((0,0,.47),(.1,.1,.94),.7),_box((.18,0,.94),(.4,.1,.08)),_sphere((.35,0,.9),(.2,.2,.12),1.4)]),
    'sign': (('표지판','signpost','sign'), [_cyl((0,0,.4),(.1,.1,.8),.7),_box((0,0,.8),(.9,.12,.35))]),
    'fence': (('울타리','fence'), [_box((x,0,.5),(.08,.1,1)) for x in (-.45,-.2,.05,.3,.45)]+[_box((0,0,z),(1,.08,.08),.8) for z in (.25,.7)]),
    'car': (('자동차','차량','car','automobile'), [_box((0,0,.36),(1,.75,.38)),_box((0,-.05,1.12),(.62,.7,.04),.8)]+_wheels()+[
        _box((-.22,-.10,.39),(.32,.40,.06),.7),_box((-.22,-.30,.57),(.32,.05,.35),.7),
        _cyl((-.22,.18,.68),(.18,.05,.18),.3)]),
    'bicycle': (('자전거','bicycle','bike'), [_sphere((0,y,.32),(.12,.55,.55),.4) for y in (-.36,.36)]+[_box((0,0,.47),(.1,.65,.12)),_box((0,-.2,.72),(.1,.1,.45)),_box((0,.25,.72),(.1,.1,.42))]),
    'bus': (('버스','bus'), [_box((0,0,.53),(1,.8,.7)),_box((0,-.41,.7),(.8,.03,.25),.4)]+_wheels()),
    'microphone': (('마이크','microphone','mic'), [_cyl((0,0,.4),(.18,.18,.8),.75),_sphere((0,0,.87),(.4,.4,.26),1.1)]),
    'stage': (('무대','stage','platform'), [_box((0,0,.18),(1,1,.36)),_box((0,0,.39),(1,1,.06),1.1)]),
    'neon': (('네온 조명','네온','neon lighting','neon light','neon'), [
        _box((x,0,.5),(.035,.08,1),1.5) for x in (-.46,.46)] + [
        _box((0,0,z),(1,.08,.035),1.5) for z in (.04,.96)]),
    'graffiti': (('그래피티','그라피티','graffiti'), [
        _box((0,0,.5),(1,.06,1),.5)] + [
        _box((x,-.045,z),(.22,.035,.12),shade) for x,z,shade in
        ((-.3,.3,1.4),(-.12,.6,.9),(.1,.4,1.3),(.3,.7,1.5),(.1,.8,.8))]),
    'spotlight': (('무대 조명','스포트라이트','stage light','spotlight'), [
        _box((0,0,.08),(.65,.65,.12),.5), _cyl((0,0,.42),(.08,.08,.65),.7),
        _sphere((0,0,.82),(.55,.5,.35),.5), _box((0,.26,.82),(.35,.035,.2),1.5)]),
    'speaker': (('스피커','speaker','loudspeaker'), [
        _box((0,0,.5),(1,.65,1),.45)] + [
        _sphere((0,.34,z),(.6,.08,.3),.9) for z in (.3,.7)]),
    'curtain': (('커튼','커텐','curtain'), [
        _box((x,0,.5),(.1,.16,1), .65 if i % 2 else 1.1)
        for i,x in enumerate((-.45,-.35,-.25,-.15,-.05,.05,.15,.25,.35,.45))]),
    'truss': (('조명 트러스','트러스','lighting truss','truss'), [
        _box((x,0,.5),(.06,.2,1),.7) for x in (-.46,.46)] + [
        _box((0,0,z),(1,.2,.04)) for z in (.04,.25,.5,.75,.96)]),
    'doll': (('인형','doll','teddy'), [_sphere((0,0,.44),(.5,.35,.5)),_sphere((0,0,.8),(.45,.4,.4),1.1)]+[_sphere((x,0,.35),(.2,.25,.45)) for x in (-.3,.3)]),
    'ball': (('공','ball'), [_sphere((0,0,.5),(1,1,1)),_sphere((0,-.46,.5),(.2,.08,.2),.7)]),
}


def scene_prop_key(label):
    text = str(label or '').casefold()
    matches = []
    for key,(aliases, parts) in CATALOG.items():
        for alias in aliases:
            if alias.isascii():
                pattern = r'(?<![a-z])' + re.escape(alias) + r'(?![a-z])'
            elif len(alias) == 1:
                pattern = r'(?<![가-힣])' + re.escape(alias) + r'(?![가-힣])'
            else:
                pattern = re.escape(alias)
            match = re.search(pattern, text)
            if match:
                matches.append((match.end(), len(alias), key))
    return max(matches, key=lambda item: (item[0], item[1]))[2] if matches else None


def scene_environment_type(label):
    key=scene_prop_key(label)
    if key is not None:
        return key if key in ('stage','wall','stairs','window','door','fence') else None
    text=str(label or '').casefold()
    for kind,pattern in (
        ('floor',r'\bfloor\b|\bground\b|바닥|지면'),
        ('road',r'\broad(?:way)?\b|\bstreet\b|도로|차도'),
        ('ceiling',r'\bceiling\b|\broof\b|천장|지붕'),
        ('terrain',r'\bterrain\b|지형'),
        ('room',r'\b(?:classroom|room|studio|interior|apartment)\b|교실|거실|스튜디오|실내')):
        if re.search(pattern,text):return kind
    return None


def scene_prop_parts(label):
    key=scene_prop_key(label)
    if key is not None:return CATALOG[key][1]
    environment=scene_environment_type(label)
    if environment in ('floor','road','ceiling','terrain'):
        return [_box((0,0,.5),(1,1,1))]
    if environment=='room':
        # Open blocking environment: a floor and a rear wall, never an enclosing cube.
        return [_box((0,0,.02),(1,1,.04)),_box((0,-.49,.5),(1,.02,1))]
    return None


def scene_support_part_indices(subject):
    parts=scene_prop_parts(subject.get('label'))
    if scene_prop_key(subject.get('label')) in ('chair','bench','sofa','bed','table') or scene_environment_type(subject.get('label'))=='room':
        return [0]
    if not parts:return [0]
    top=max(p[1][2]+p[2][2]/2 for p in parts)
    return [i for i,p in enumerate(parts) if abs(p[1][2]+p[2][2]/2-top)<1e-6]


def scene_support_is_planar(subject):
    parts=scene_prop_parts(subject.get('label'))
    return (all(parts[i][0]=='box' for i in scene_support_part_indices(subject)) if parts else subject.get('shape')=='box')


def scene_support_bounds(subject):
    parts=scene_prop_parts(subject.get('label')) or [('box',(0,0,.5),(1,1,1),1)]
    selected=[parts[i] for i in scene_support_part_indices(subject)]
    return ([min(p[1][i]-p[2][i]/2 for p in selected) for i in range(3)],
            [max(p[1][i]+p[2][i]/2 for p in selected) for i in range(3)])


def scene_geometry_base(subject):
    parts=scene_prop_parts(subject.get('label')) or [('box',(0,0,.5),(1,1,1),1)]
    return min(p[1][2]-p[2][2]/2 for p in parts)*subject['size'][2] if subject.get('kind')=='prop' else 0


def is_display_prop(label):
    parts = scene_prop_parts(label)
    return parts is not None and any(parts == CATALOG[key][1] for key in ('display', 'monitor', 'blackboard'))


def scene_anchor_definitions(subject):
    """Catalog-owned local unit anchors, separate from visual support surfaces."""
    key=scene_prop_key(subject.get('label'))
    if key=='car':
        base=scene_geometry_base(subject)/subject['size'][2]
        anchors={'seat':[-.22,-.10,.42],'left_contact':[-.255,.18,.68],
                 'right_contact':[-.185,.18,.68],'camera':[-.22,.32,.86]}
        return {k:[v[0],v[1],v[2]-base] for k,v in anchors.items()}
    if key in ('chair','bench','sofa','bed'):
        low,high=scene_support_bounds(subject)
        return {'seat':[(low[0]+high[0])/2,(low[1]+high[1])/2,high[2]]}
    return {}
