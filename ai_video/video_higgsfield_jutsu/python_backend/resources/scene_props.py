"""Small, bounded blocking models, expressed in each entity's local unit box."""
import math
import math
import re
from functools import lru_cache


def scene_seat_xy(support, desired, shared=False):
    """Shared seating preserves authored offsets inside the rotated seat surface."""
    long_seat = scene_prop_key(support) in ('sofa', 'bench', 'subway_seat')
    if not shared and not long_seat:
        return support['position'][:2]
    import math
    angle=math.radians(support['yaw']);c,s=math.cos(angle),math.sin(angle)
    dx,dy=desired[0]-support['position'][0],desired[1]-support['position'][1]
    local=[c*dx+s*dy,-s*dx+c*dy]
    low,high=scene_support_bounds(support)
    if long_seat:
        # Keep the pelvis supported while leaving room for the bent legs at the front.
        depth = (high[1] - low[1]) * support['size'][1]
        local[1] = high[1] * support['size'][1] - min(.12, depth / 2)
        if not shared:
            local[0] = 0.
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


SWING_TOOL_KEYS = ('sports_racket', 'baseball_bat', 'golf_club', 'billiard_cue', 'oar', 'fishing_rod')

CATALOG = {
    'blackboard': (('칠판','화이트보드','blackboard','whiteboard','chalkboard'), [
        _box((0,0,.5),(1,.12,1)), _box((0,.08,.5),(.94,.04,.9),.8),
        _box((0,.13,.04),(1,.22,.06),1.2)]),
    'table': (('테이블','식탁','책상','탁자','작업대','분류대','table','desk','workbench','sorting table'), [_box((0,0,.78),(1,1,.12))]+_legs(.72)),
    'chair': (('의자','안락의자','안락 의자','chair','armchair'), [_box((0,0,.48),(.9,.85,.12)), _box((0,-.38,.74),(.9,.1,.52))]+_legs(.42)),
    'sofa': (('소파','쇼파','sofa','couch'), [_box((0,0,.31),(1,.9,.5)),_box((0,-.4,.72),(1,.18,.55),.85),_box((-.45,0,.55),(.1,.9,.4),.85),_box((.45,0,.55),(.1,.9,.4),.85)]),
    'bed': (('침대','bed'), [_box((0,0,.3),(1,1,.35)),_box((0,-.43,.65),(1,.14,.65),.8),_box((0,-.24,.52),(.6,.25,.12),1.15)]),
    'retail_shelf': (('진열대','상품 진열대','retail shelf','display shelf'), [
        _box((-.47,0,.45),(.06,.78,.90)),_box((.47,0,.45),(.06,.78,.90)),
        _box((0,0,.70),(1,.89,.045),1.17),_box((0,0,.33),(1,.89,.045),.83),
        _box((0,-.35,.39),(1,.06,.78),.72)]),
    'retail_product': (('상품','포장 상품','packaged product'), [
        _box((0,0,.5),(1,1,1)),_box((0,.51,.55),(.78,.02,.55),1.27)]),
    'basket': (('장바구니','쇼핑 바구니','바구니','shopping basket','basket'), [
        _box((0,0,.12),(.88,.88,.24)),_box((0,.46,.36),(.98,.08,.55)),
        _box((0,-.46,.36),(.98,.08,.55)),_box((-.46,0,.36),(.08,.90,.55)),
        _box((.46,0,.36),(.08,.90,.55)),_box((0,0,.91),(.94,.065,.08),.70),
        _box((-.46,0,.75),(.065,.065,.36),.70),_box((.46,0,.75),(.065,.065,.36),.70)]),
    'pos_terminal': (('pos 단말기','포스 단말기','pos terminal','cash register'), [
        _box((0,0,.17),(1,.94,.29)),_box((0,-.21,.58),(.88,.12,.71)),
        _box((0,-.14,.60),(.77,.04,.55),1.4)]),
    'barcode_scanner': (('바코드 스캐너','barcode scanner'), [
        _box((0,0,.17),(.78,.72,.32)),_box((0,0,.56),(.23,.22,.73)),
        _box((0,.16,.88),(.83,.51,.24),.74)]),
    'shelf': (('선반','책장','shelf','shelves','bookcase'), [_box((x,0,.5),(.08,.7,1)) for x in (-.46,.46)]+[_box((0,0,z),(1,.7,.07),.8) for z in (.08,.38,.68,.95)]),
    'door': (('문','출입구','출입문','entrance','door'), [_box((0,0,.5),(1,.15,1)),_sphere((.36,.1,.48),(.08,.08,.08),1.4)]),
    'window': (('창문','window'), [_box((x,0,.5),(.08,.16,1)) for x in (-.46,.46)]+[_box((0,0,z),(1,.16,.08)) for z in (.04,.5,.96)]+[_box((0,0,.5),(.06,.1,1))]),
    'ramp': (('경사로','등산로','ramp','hiking trail'), [_p('wedge',(0,0,.5),(1,1,1))]),
    'stairs': (('계단','stairs','staircase','steps'), [_box((0,-.4+i*.2,(i+1)*.1),(1,.2,(i+1)*.2)) for i in range(5)]),
    'wall': (('벽','wall'), [_box((0,0,.5),(1,.22,1)),_box((0,-.12,.08),(1,.04,.12),.8)]),
    'tree': (('나무','트리','tree'), [_cyl((0,0,.35),(.18,.18,.7),.55),_sphere((0,0,.78),(.9,.9,.45),1.1),_sphere((-.2,.05,.72),(.55,.6,.36))]),
    'flower': (('꽃','flower'), [_cyl((0,0,.35),(.07,.07,.7),.65),_sphere((0,0,.8),(.22,.22,.18),1.3)]+[_sphere((x,y,.8),(.28,.28,.15)) for x,y in ((-.22,0),(.22,0),(0,-.22),(0,.22))]),
    'rock': (('바위','돌','rock','boulder','stone'), [_sphere((0,0,.38),(1,.8,.7)),_sphere((.25,.1,.5),(.45,.45,.5),.85)]),
    'pot': (('화분','flowerpot','plant pot','plantpot'), [_cyl((0,0,.22),(.65,.65,.44),.75),_cyl((0,0,.62),(.08,.08,.45),.7),_sphere((0,0,.8),(.8,.8,.4),1.1)]),
    'fridge': (('냉장고','냉장 진열대','refrigerator','fridge','refrigerated display'), [
        _box((0,.47,.5),(1,.08,1),1.2), _box((.37,.54,.60),(.09,.10,.21),.50),
        _box((0,-.46,.5),(1,.08,1),.78), _box((-.47,0,.5),(.06,1,1)),
        _box((.47,0,.5),(.06,1,1)), _box((0,0,.97),(1,1,.06)),
        _box((0,0,.61),(.9,.86,.035),1.15), _box((0,0,.035),(1,1,.07))]),
    'sink': (('싱크대','세면대','sink','washbasin'), [
        _box((0,0,.42),(1,.94,.84)), _box((0,0,.87),(.60,.64,.10),.60),
        _box((0,-.32,.94),(1,.36,.12),1.18), _box((0,.32,.94),(1,.36,.12),1.18),
        _cyl((0,-.28,1.10),(.08,.10,.25),1.45), _box((0,-.17,1.21),(.08,.24,.05),1.45)]),
    'cabinet': (('수납장','옷장','cabinet','wardrobe'), [_box((0,0,.5),(1,1,1))]
        + [_box((x,.53,.5),(.46,.05,.88),1.08) for x in (-.24,.24)]
        + [_box((x,.58,.56),(.04,.07,.12),.45) for x in (-.09,.09)]),
    'cutting_board': (('도마','cutting board'), [_box((0,0,.5),(1,1,1),1.12)]),
    'knife': (('칼','식칼','부엌칼','knife'), [
        _box((-.2,0,.62),(.60,.60,.55),1.35), _box((.28,0,.52),(.44,.84,.78),.48)]),
    'ingredient': (('식재료','재료','채소','야채','vegetable','vegetables','ingredient'), [
        _box((x,0,.48),(.30,.83,.91),shade) for x,shade in ((-.30,.83),(0,1.13),(.30,.92))]),
    'pot_can': (('냄비','cooking pot','saucepan'), [
        _cyl((0,0,.4),(.82,.85,.78)), _cyl((0,0,.82),(.86,.88,.10),1.26),
        _sphere((0,0,.93),(.20,.19,.13),.72)]),
    'pan': (('프라이팬','후라이팬','frying pan','skillet'), [
        _cyl((-.18,0,.34),(.66,.90,.63)), _box((.29,0,.66),(.44,.17,.27),.72)]),
    'cup': (('컵','머그','머그컵','찻잔','커피잔','커피 잔','teacup','cup','mug'), [_cyl((0,0,.4),(.72,.72,.8)),_box((.43,0,.52),(.14,.18,.35),.8),_box((.34,0,.67),(.23,.18,.08),.8)]),
    'counter': (('카운터','서비스 카운터','조리대','계산대','worktop','service counter','checkout counter','counter'), [
        _box((0,0,.45),(.97,.88,.9)), _box((0,0,.95),(1,1,.1),1.2)]),
    'coffee_machine': (('커피머신','커피 머신','에스프레소 머신','espresso machine','coffee machine'), [
        _box((0,-.12,.6),(1,.72,.8)), _box((0,.21,.1),(1,.58,.2),.7),
        _box((0,.21,.56),(.22,.22,.16),.55), _box((.29,.26,.79),(.2,.03,.1),1.5)]),
    'tray': (('트레이','쟁반','tray'), [
        _box((0,0,.2),(1,1,.4)), _box((0,-.47,.52),(1,.06,.35),.8),
        _box((0,.47,.52),(1,.06,.35),.8)]),
    'menu_board': (('메뉴판','menu board','menu sign'), [
        _box((0,0,.5),(1,.25,1)), _box((0,.15,.5),(.9,.03,.86),.7)]
        + [_box((0,.18,z),(.63,.02,.035),1.8) for z in (.28,.48,.68)]),
    'cake_display': (('케이크 진열장','진열장','cake display','display case'), [
        _box((0,0,.1),(1,1,.2)), _box((0,-.46,.56),(1,.08,.88),.8),
        _box((0,0,.95),(1,1,.1),1.2)]
        + [_cyl((x,0,z),(.24,.48,.17),shade)
           for x,shade in ((-.25,1.12),(.22,1.38)) for z in (.32,.65)]),
    'napkin': (('냅킨','napkin'), [_box((0,0,.35),(1,1,.7),1.1), _box((-.05,.05,.8),(.75,.75,.2),.9)]),
    'bottle': (('병','물병','bottle'), [_cyl((0,0,.38),(.65,.65,.76)),_cyl((0,0,.82),(.25,.25,.2),.85),_cyl((0,0,.96),(.29,.29,.08),.65)]),
    'book': (('책','book'), [_box((0,0,.5),(1,.75,.82)),_box((0,0,.91),(1,.8,.08),.7),_box((-.47,0,.5),(.07,.8,.9),.7),_box((0,0,.85),(.96,.74,.018),1.2)]),
    'box': (('상자','박스','box','package'), [_box((0,0,.45),(1,1,.9)),_box((0,0,.93),(1.02,1.02,.1),.8)]),
    'bag': (('가방','배낭','bag','handbag','backpack'), [_box((0,0,.4),(.9,.4,.8)),_box((-.25,0,.88),(.08,.12,.25),.7),_box((.25,0,.88),(.08,.12,.25),.7),_box((0,0,.99),(.55,.12,.08),.7)]),
    'phone': (('휴대전화','휴대폰','스마트폰','핸드폰','phone','smartphone'), [_box((0,0,.5),(.65,.12,1)),_box((0,-.07,.53),(.53,.02,.75),.35)]),
    'keyboard': (('키보드','keyboard'), [_box((0,0,.35),(1,1,.7)),
        _box((0,.02,.8),(.88,.82,.2),1.25)]),
    'mouse': (('마우스','computer mouse','mouse'), [_sphere((0,0,.38),(.9,1,.76)),_box((0,.14,.76),(.14,.23,.08),.65)]),
    'partition': (('사무실 파티션','파티션','칸막이','office partition','partition','divider'),
        [_box((0,0,.54),(1,.32,.84)),_box((0,0,.96),(1,.42,.08),.75)]
        +[_box((x,0,.09),(.11,1,.18),.8) for x in (-.39,.39)]),
    'printer': (('프린터','복합기','printer'), [_box((0,0,.42),(1,.9,.84)),
        _box((0,-.43,.58),(.75,.1,.08),.5),_box((0,0,.87),(.75,.73,.08),1.2)]),
    'drawer': (('서랍장','서랍','filing cabinet','drawer cabinet','drawer'), [_box((0,0,.5),(1,1,1))]
        +[_box((0,.52,z),(.83,.04,.23),1.15) for z in (.2,.5,.8)] + [_box((0,.29,.44),(.76,.55,.10),.9),
          _box((0,.56,.5),(.29,.05,.06),.65)]),
    'button': (('버튼','스위치','button','switch'), [_box((0,0,.3),(1,1,.6)),
        _cyl((0,0,.67),(.56,.56,.28),1.45)]),
    'desk_phone': (('전화기','유선전화','desk phone','landline'), [_box((0,0,.33),(.85,.9,.66)),
        _box((-.24,0,.72),(.24,1,.24),.7)]),
    'document': (('서류','자료집','문서','document','paper'), [_box((0,0,.4),(1,1,.8)),
        _box((0,0,.84),(.96,.96,.15),1.12)]),
    'projector': (('프로젝터','빔프로젝터','projector'), [_box((0,0,.44),(1,1,.88)),
        _cyl((.25,-.42,.55),(.26,.23,.28),.6),_box((0,.22,.92),(.38,.31,.04),.82)]),
    'pen': (('펜','볼펜','pen'), [_box((0,0,.43),(.86,.55,.58)),
        _box((-.43,0,.42),(.13,.32,.36),.5)]),
    'monitor': (('모니터','monitor'), [_box((0,0,.65),(1,.12,.65)),_box((0,0,.25),(.1,.12,.3),.7),_box((0,0,.07),(.5,.4,.1),.7)]),
    'display': (('스크린','led 스크린','안내 디스플레이','화면판','전광판','그래프','screen','display panel','graph','chart'), [
        _box((0,0,.5),(1,.12,1),.55), _box((0,.075,.5),(.93,.03,.90),1.1)]),
    'laptop': (('노트북','laptop'), [_box((0,0,.15),(1,.9,.12)),_box((0,-.4,.55),(1,.1,.8)),_box((0,-.34,.58),(.85,.02,.65),.35)]),
    'camera': (('카메라','camera'), [_box((0,0,.5),(1,.65,.6)),_cyl((0,-.4,.5),(.4,.4,.3),.45),_box((.25,0,.86),(.25,.3,.12),.75)]),
    'plate': (('접시','plate'), [_cyl((0,0,.1),(1,1,.18)),_cyl((0,0,.19),(.7,.7,.04),.85)]),
    'bowl': (('그릇','bowl'), [_cyl((0,0,.32),(.85,.85,.55)),_cyl((0,0,.62),(1,1,.1),.8)]),
    'fork': (('포크','fork'), [_box((0,0,.42),(.16,.45,.75)),
        _box((0,0,.78),(.65,.65,.15))]+[_box((x,0,.91),(.14,.55,.17)) for x in (-.23,0,.23)]),
    'spoon': (('숟가락','스푼','spoon'), [_box((0,0,.37),(.17,.4,.71)),
        _sphere((0,0,.78),(.72,.46,.43))]),
    'food': (('음식','food','meal'), [_box((0,0,.08),(1,1,.12),.8),_sphere((0,0,.35),(.7,.7,.55),1.15)]),
    'drink': (('음료','음료수','drink','beverage'), [_cyl((0,0,.4),(.65,.65,.8)),_cyl((0,0,.82),(.7,.7,.08),.8),_cyl((.15,0,.92),(.05,.05,.16),1.3)]),
    'intersection_road': (('차도','교차로 노면','roadway','intersection road'), [_box((0,0,.5),(1,1,1))]),
    'sidewalk': (('인도','보도','sidewalk','pavement'), [_box((0,0,.5),(1,1,1))]),
    'crosswalk': (('횡단보도','crosswalk','zebra crossing'), [
        _box((x,0,.5),(.073,1,1)) for x in (-.445,-.335,-.225,-.115,0,.115,.225,.335,.445)]),
    'stop_line': (('정지선','stop line'), [_box((0,0,.5),(1,1,1))]),
    'traffic_signal': (('차량신호등','차량 신호등','신호등','traffic signal','traffic light'), [
        _cyl((0,0,.43),(.21,.28,.86),.83),_box((0,0,.87),(.85,.6,.25),.70),
        _sphere((0,.33,.925),(.48,.16,.069)),_sphere((0,.33,.815),(.48,.16,.069))]),
    'pedestrian_signal': (('보행신호등','보행 신호등','pedestrian signal','walk signal'), [
        _cyl((0,0,.44),(.18,.25,.88),.8),_box((0,0,.88),(.91,.68,.23),.63),
        _box((0,.36,.93),(.49,.12,.065)),_box((0,.36,.827),(.49,.12,.065))]),
    'bollard': (('볼라드','bollard'), [
        _cyl((0,0,.45),(.67,.67,.90)),_cyl((0,0,.76),(.72,.72,.11),1.45),
        _sphere((0,0,.91),(.63,.63,.18),.84)]),
    'building': (('건물','building'), [_box((0,0,.5),(1,1,1),.84)]
        + [_box((x,.51,z),(.25,.015,.14),1.35) for x in (-.31,0,.31) for z in (.28,.54,.80)]),
    'guardrail': (('가드레일','guardrail'), [
        _box((0,0,.63),(1,.22,.18)),
        _box((0,0,.84),(1,.16,.09),1.17)]+[
        _box((x,0,.39),(.065,.30,.78),.69) for x in (-.42,0,.42)]),
    'subway_floor': (('지하철 바닥','객실 바닥','subway floor'), [_box((0,0,.5),(1,1,1))]),
    'subway_shell': (('지하철 객실','subway carriage','subway interior'), [
        _box((0,-.49,.19),(1,.045,.38),.85),_box((0,-.49,.89),(1,.045,.22),.85),
        _box((0,0,.97),(1,1,.06),1.05),
        _box((-.49,-.49,.52),(.023,.08,.96)),
        _box((.49,-.49,.52),(.023,.08,.96))]),
    'subway_strap': (('지하철 손잡이','천장 손잡이','subway strap','grab strap'), [
        _box((0,0,.73),(.24,.33,.54)),_box((-.43,0,.27),(.12,.28,.45)),
        _box((.43,0,.27),(.12,.28,.45)),_box((0,0,.10),(1,.32,.12)),
        _box((0,0,.44),(1,.32,.12))]),
    'subway_pole': (('지하철 기둥','subway pole'), [
        _cyl((0,0,.48),(.78,.78,.96)),_cyl((0,0,.033),(1,1,.066),.75)]),
    'subway_door': (('지하철 출입문','subway door'), [
        _box((-.25,0,.5),(.49,1,1),1.16),_box((.25,0,.5),(.49,1,1),.96)]),
    'subway_route_map': (('노선도','route map','subway map'), [
        _box((0,0,.5),(1,.64,1),1.26),_box((0,.34,.52),(.92,.07,.075),.54)]+[
        _sphere((x,.39,.52),(.055,.09,.15),.74) for x in (-.35,-.18,0,.18,.35)]),
    'podium': (('연단','사회자 연단','podium','lectern'), [
        _box((0,0,.08),(.82,.87,.16),.7),_box((0,0,.49),(.69,.64,.82)),
        _box((0,0,.91),(1,1,.18),1.22)]),
    'award_plaque': (('상패','award plaque','plaque'), [
        _box((0,0,.10),(.89,.71,.20),.61),_box((0,0,.52),(.85,.31,.86),1.27),
        _box((0,.17,.59),(.65,.035,.59),1.45)]),
    'banner': (('현수막','banner'), [
        _box((0,0,.49),(1,.5,.94)),_box((0,.26,.57),(.73,.025,.12),1.48),
        _box((0,.26,.39),(.51,.025,.06),1.32)]),
    'bouquet': (('꽃다발','bouquet'), [_box((0,0,.37),(.42,.43,.70),.64)]+[
        _sphere((x,y,.78),(.35,.34,.34),shade)
        for x,y,shade in ((-.26,0,.82),(.22,-.17,1.27),(0,.21,1.50))]),
    'walkway': (('산책로','보행로','walking path','walkway'), [_box((0,0,.5),(1,1,1))]),
    'lawn': (('잔디','잔디밭','lawn','grass lawn'), [_box((0,0,.5),(1,1,1))]),
    'flowerbed': (('화단','flower bed','flowerbed'), [
        _box((0,0,.14),(1,1,.28),.60)] + [
        _sphere((x,y,.55),(.24,.25,.65),shade)
        for x,y,shade in ((-.32,-.22,1.15),(-.16,.18,.81),(0,0,1.5),(.19,-.17,1.14),(.34,.16,.92))]),
    'trash_bin': (('쓰레기통','휴지통','trash bin','litter bin'), [
        _cyl((0,0,.43),(.86,.87,.86)),_cyl((0,0,.88),(.98,.98,.12),1.2),
        _box((0,.44,.75),(.49,.08,.13),.32)]),
    'fountain': (('분수','fountain'), [
        _cyl((0,0,.16),(1,1,.32)),_cyl((0,0,.33),(.86,.86,.09),.60),
        _cyl((0,0,.47),(.15,.15,.33),.90),_cyl((0,0,.65),(.43,.43,.08),1.24),
        _cyl((0,0,.83),(.055,.055,.32),1.65),_sphere((0,0,.97),(.13,.13,.09),1.45)]),
    'bench': (('벤치','bench'), [_box((0,0,.48),(1,.55,.1)),_box((0,-.24,.75),(1,.1,.45))]+_legs(.43)),
    'streetlight': (('가로등','streetlight','street lamp'), [_cyl((0,0,.47),(.1,.1,.94),.7),_box((.18,0,.94),(.4,.1,.08)),_sphere((.35,0,.9),(.2,.2,.12),1.4)]),
    'sign': (('표지판','안내판','park sign','signpost','sign'), [_cyl((0,0,.4),(.1,.1,.8),.7),_box((0,0,.8),(.9,.12,.35))]),
    'fence': (('울타리','fence'), [_box((x,0,.5),(.08,.1,1)) for x in (-.45,-.2,.05,.3,.45)]+[_box((0,0,z),(1,.08,.08),.8) for z in (.25,.7)]),
    'car': (('자동차','차량','car','automobile'), [_box((0,0,.36),(1,.75,.38)),_box((0,-.05,1.12),(.62,.7,.04),.8)]+_wheels()+[
        _box((-.22,-.10,.39),(.32,.40,.06),.7),_box((-.22,-.30,.57),(.32,.05,.35),.7),
        _cyl((-.22,0,.80),(.18,.05,.18),.3),
        _box((-.22,-.018,.80),(.16,.028,.013),1.15),
        _box((-.04,-.02,.53),(.04,.035,.16),.6),
        _box((-.28,.06,.27),(.09,.11,.045),.55),_box((-.16,.06,.27),(.09,.11,.045),.55)]),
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
    'ball': (('공','축구공','축구 볼','농구공','배구공','야구공','테니스공','탁구공','골프공','볼링공',
              'ball','soccer ball','tennis ball',
              'ping pong ball','golf ball','bowling ball'),
             [_sphere((0,0,.5),(1,1,1)),_sphere((0,-.46,.5),(.2,.08,.2),.7)]),
}


CATALOG.update({
    'sliding_door': (('자동문','엘리베이터 문','스크린도어','sliding door','elevator door','platform screen door'), [
        _box((x,0,.5),(.49,.10,1)) for x in (-.25,.25)]),
    'blanket': (('이불','blanket'), [_box((0,0,.50),(1,1,.65)),_box((0,.38,.72),(1,.20,.28),1.2)]),
    'towel': (('수건','towel'), [_box((0,0,.48),(1,1,.8))]),
    'toothbrush': (('칫솔','toothbrush'), [_box((-.08,0,.3),(.84,.4,.4)),_box((.4,0,.6),(.2,.65,.8),1.3)]),
    'swivel_chair': (('회전의자','회전 의자','swivel chair'), [
        *CATALOG['chair'][1][:2],_cyl((0,0,.23),(.12,.12,.46)),_cyl((0,0,.05),(.9,.9,.10),.7)]),
    'trekking_pole': (('등산 스틱','등산스틱','trekking pole'), [
        _cyl((0,0,.49),(.22,.22,.98)),_cyl((0,0,.9),(.72,.72,.14),.65)]),
    'rock': (('바위','boulder','rock'), [_sphere((0,0,.48),(1,1,.96))]),
    'flat_rock': (('평평한 바위','flat-topped rock'), [
        _box((0,0,.31),(1,.95,.62)),_box((0,0,.73),(.82,.79,.22))]),
    'dumbbell': (('덤벨','dumbbell'), [_box((0,0,.5),(1,.23,.23))]+[
        _box((x,0,.5),(.22,1,1),.68) for x in (-.39,.39)]),
    'barbell': (('바벨','barbell'), [_box((0,0,.5),(1,.11,.11))]+[
        _box((x,0,.5),(.17,1,1),.68) for x in (-.415,.415)]),
    'exercise_bench': (('운동 벤치','웨이트 벤치','exercise bench'), [
        _box((0,0,.9),(1,1,.2)),_box((0,-.35,.42),(.67,.12,.84)),_box((0,.35,.42),(.67,.12,.84))]),
    'treadmill': (('러닝머신','트레드밀','treadmill'), [
        _box((0,0,.06),(1,1,.12)),_box((0,.44,.52),(.92,.11,.09),.7)]+[
        _box((x,.44,.28),(.07,.07,.52)) for x in (-.45,.45)]),
})
CATALOG.update({
    'nightstand': (('협탁','nightstand','bedside table'), [_box((0,0,.92),(1,1,.16)),_box((0,0,.44),(.91,.9,.88))]),
    'pillow': (('베개','pillow'), [_box((0,0,.5),(.91,.86,.82),1.2)]),
    'cushion': (('쿠션','cushion'), [_box((0,0,.5),(.89,.89,.84),1.2)]),
    'tv': (('텔레비전','tv','television'), [_box((0,0,.59),(1,.12,.77)),_box((0,0,.60),(.92,.035,.68),.56),_box((0,0,.13),(.46,.62,.19))]),
    'remote': (('리모컨','remote control'), [_box((0,0,.45),(1,1,.9))]+[
        _box((0,y,.94),(.54,.08,.12),1.4) for y in (-.32,-.15,.02,.24)]),
    'rug': (('러그','카펫','rug','carpet'), [_box((0,0,.5),(1,1,1))]),
    'mirror': (('거울','룸미러','mirror'), [_box((0,0,.5),(1,1,1),.6),
        _box((0,.40,.5),(.91,.21,.89),1.65)]),
    'faucet': (('수전','수도꼭지','faucet'), [_cyl((0,0,.35),(.24,.24,.70)),
        _box((0,-.18,.76),(.24,.57,.20)),_cyl((0,-.39,.64),(.22,.13,.25))]),
    'soap': (('비누','soap'), [_box((0,0,.45),(.88,.86,.84),1.2)]),
    'toilet': (('변기','toilet'), [_box((0,-.26,.67),(.75,.39,.66)),
        _sphere((0,.12,.42),(.84,.72,.50)),_cyl((0,.10,.18),(.63,.56,.36))]),
    'shower': (('샤워부스','shower booth'), [_box((0,0,.016),(1,1,.032))]+[
        _box((x,y,.5),(.025,.025,1),1.35) for x in (-.48,.48) for y in (-.48,.48)]),
    'desk_lamp': (('스탠드','탁상 조명','desk lamp'), [
        _cyl((0,0,.08),(.68,.67,.16)),_box((0,-.15,.52),(.10,.10,.82)),
        _box((0,.15,.87),(.62,.52,.13),1.5)]),
    'handrail': (('난간','손잡이 레일','handrail','railing'), [_box((0,0,.93),(1,1,.12))]+[_box((x,0,.43),(.045,.58,.86)) for x in (-.44,0,.44)]),
    'lift_cabin': (('엘리베이터','승강기','elevator cabin'), [
        _box((0,0,.018),(1,1,.036)),_box((0,-.47,.5),(1,.06,1),.78),
        _box((-.48,0,.45),(.04,1,.90),.87)]),
    'car_cabin': (('자동차 내부','자동차 실내','차량 내부','car interior'), [
        _box((0,0,.045),(1,1,.09),.70),_box((0,.43,.56),(1,.19,.22),.62),
        _box((-.47,0,.22),(.06,1,.39),.89),_box((.47,0,.22),(.06,1,.39),.89)]+[
        _box((x,.44,.85),(.035,.09,.29),.86) for x in (-.48,.48)]),
    'driver_seat': (('운전석','운전석 좌석','driver seat'), [_box((0,0,.45),(.91,.92,.21)),_box((0,-.38,.75),(.85,.18,.49)),_box((0,0,.18),(.48,.55,.38))]),
    'steering_wheel': (('핸들','스티어링 휠','steering wheel'), [
        *[_box((.42*math.cos(i*math.pi/4),0,.50+.42*math.sin(i*math.pi/4)),(.20,.11,.23)) for i in range(8)],_box((0,0,.50),(.10,.15,.79))]),
    'seat_belt': (('안전벨트','seat belt'), [_box((0,0,.50),(1,1,1),.65)]),
    'gearshift': (('기어','변속기','gearshift'), [_cyl((0,0,.43),(.24,.24,.86)),
        _sphere((0,0,.85),(.72,.71,.29))]),
    'pedal': (('페달','pedal'), [_box((0,0,.50),(.84,.82,1))]),
    'platform_floor': (('플랫폼 바닥','승강장 바닥','platform floor'), [_box((0,0,.5),(1,1,1))]),
    'safety_line': (('안전선','safety line'), [_box((0,0,.5),(1,1,1),1.35)]),
    'train': (('열차','지하철 열차','train'), [_box((0,.42,.5),(1,.14,1)),
        _box((0,0,.05),(1,1,.10)),_box((0,-.48,.86),(1,.08,.26),1.25)]+[
        _box((x,-.48,.44),(.21,.08,.67),1.18) for x in (-.39,-.18,.18,.39)]),
    'lane_line': (('차선','lane marking'), [
        _box((0,y,.5),(1,.085,1)) for y in (-.42,-.28,-.14,0,.14,.28,.42)]),
    'sand': (('모래사장','sand bank'), [_box((0,0,.5),(1,1,1))]),
    'wave_surface': (('파도','바다','waves','ocean'), [_box((0,0,.33),(1,1,.66))]+[
        _box((0,y,.73),(1,.035,.27),1.45) for y in (-.34,-.14,.12,.36)]),
    'water': (('강물','river water'), [_box((0,0,.5),(1,1,1))]),
    'parasol': (('파라솔','parasol','beach umbrella'), [
        _cyl((0,0,.41),(.035,.035,.82)),_sphere((0,0,.86),(.97,.97,.24),1.2)]),
    'beach_ball': (('비치볼','beach ball'), [_sphere((0,0,.5),(1,1,1)),_sphere((.1,0,.95),(.27,.3,.09),1.5)]),
    'pitch': (('경기장 라인','축구장 바닥','pitch markings'), [
        _box((0,0,.25),(1,1,.5)), _box((0,.0,.67),(.93,.006,.34),1.6)]+[
        _box((x,0,.67),(.008,.96,.34),1.6) for x in (-.46,.46)]+[
        _box((0,y,.67),(.93,.006,.34),1.6) for y in (-.48,.48)]),
    'goal': (('골대','goalpost','football goal'), [_box((x,0,.48),(.04,.11,.96),1.5) for x in (-.48,.48)]+[
        _box((0,0,.965),(1,.11,.07),1.5)]+[
        _box((x,.46,.47),(.015,.018,.85),.9) for x in (-.42,-.28,-.14,0,.14,.28,.42)]),
    'bleachers': (('관중석','bleachers'), [
        _box((0,-.36+i*.24,(i+1)*.12),(1,.23,(i+1)*.24)) for i in range(4)]),
    'weight_rack': (('덤벨 랙','덤벨랙','웨이트 랙','weight rack','dumbbell rack'), [
        _box((0,0,.945),(1,1,.11))]+_legs(.89)),
})
CATALOG.update({
    'sports_court': (('구기 코트','sports court'), [
        _box((0,0,.41),(1,1,.82)),
        *[_box((x,0,.92),(.012,.97,.14),1.8) for x in (-.46,.46)],
        *[_box((0,y,.92),(.93,.014,.14),1.8) for y in (-.48,0,.48)]]),
    'ball_diamond': (('야구장 내야','baseball diamond'), [
        _box((0,0,.36),(1,1,.72)), _box((0,0,.85),(.68,.68,.25),1.45),
        *[_box((x,y,.92),(.07,.07,.15),2.) for x,y in ((0,-.29),(.29,0),(0,.29),(-.29,0))]]),
    'golf_green': (('골프 그린','golf green'), [
        _box((0,0,.38),(1,1,.76)), _cyl((0,.30,.78),(.37,.29,.24),1.3),
        _cyl((0,.35,.97),(.024,.024,.06),.25)]),
    'bowling_lane': (('볼링 레인','bowling lane'), [
        _box((0,0,.48),(.86,1,.91)),
        *[_box((x,0,.40),(.065,1,.80),.48) for x in (-.46,.46)]]),
    'court_net': (('코트 네트','court net'), [
        *[_box((x,0,.50),(.025,.9,1)) for x in (-.48,.48)],
        *[_box((0,0,z),(.96,.26,.013),1.6) for z in (.70,.77,.84,.91,.98)],
        *[_box((i*.08,0,.84),(.006,.18,.28),1.2) for i in range(-5,6)]]),
    'basketball_hoop': (('농구 골대','basketball hoop'), [
        _cyl((0,.38,.48),(.09,.13,.96)), _box((0,.29,.92),(1,.11,.20),1.65),
        *[_sphere((.145*math.cos(i*math.tau/12),-.13+.19*math.sin(i*math.tau/12),.80),
                   (.08,.12,.022),1.6) for i in range(12)]]),
    'table_tennis_table': (('탁구대','table tennis table'), [
        _box((0,0,.94),(1,1,.075)), _box((0,0,.997),(1,.014,.015),1.8),
        *[_box((x,y,.45),(.065,.065,.9),.52) for x in (-.39,.39) for y in (-.39,.39)]]),
    'billiard_table': (('당구대','billiard table'), [
        _box((0,0,.89),(1,1,.13)), *[_box((x,0,.975),(.07,1,.05),.64) for x in (-.46,.46)],
        *[_box((0,y,.975),(1,.065,.05),.64) for y in (-.46,.46)],
        *[_box((x,y,.42),(.10,.10,.84),.59) for x in (-.38,.38) for y in (-.38,.38)]]),
    'sports_racket': (('라켓','테니스채','배드민턴채','탁구채','racket','paddle'), [
        _cyl((0,0,.23),(.25,.24,.46),.67), _sphere((0,0,.71),(1,.22,.58),1.35),
        _sphere((0,.018,.71),(.71,.13,.43),.68)]),
    'baseball_bat': (('야구 배트','야구 방망이','baseball bat'), [
        _cyl((0,0,.23),(.42,.42,.46),.64), _cyl((0,0,.69),(.9,.9,.62))]),
    'baseball_glove': (('야구 글러브','포수 미트','baseball glove'), [
        _sphere((0,0,.42),(.86,1,.68)), *[_sphere((i*.18,0,.68),(.29,.8,.56),1.15) for i in (-2,-1,0,1)]]),
    'golf_club': (('골프채','골프 클럽','golf club'), [
        _cyl((0,0,.54),(.22,.39,.88),.95), _box((.18,0,.079),(.60,.76,.11),.45)]),
    'bowling_pin': (('볼링 핀','bowling pin'), [
        _sphere((0,0,.34),(1,1,.64),1.35), _cyl((0,0,.63),(.42,.42,.24),.75),
        _sphere((0,0,.84),(.51,.51,.28),1.35)]),
    'billiard_cue': (('당구 큐','큐대','billiard cue'), [
        _cyl((0,0,.31),(1,1,.62),.65), _cyl((0,0,.79),(.66,.66,.40),1.35)]),
    'shuttlecock': (('셔틀콕','shuttlecock'), [
        _sphere((0,0,.17),(.56,.56,.34),.77),
        *[_box((.25*math.cos(i*math.tau/8),.25*math.sin(i*math.tau/8),.61),
               (.15,.15,.71),1.32) for i in range(8)]]),
})

CATALOG.update({
    'suitcase': (('여행가방','캐리어','suitcase'), [
        _box((0,0,.28),(1,.91,.57)), _box((0,0,.63),(1,.91,.13),1.23),
        _box((0,-.46,.48),(.35,.09,.14),.61)]),
    'hairbrush': (('머리빗','헤어 브러시','hairbrush'), [
        _box((0,0,.29),(.32,.50,.58),.7), _box((0,0,.76),(.89,.66,.46)),
        *[_box((x,.37,.76),(.10,.17,.38),.75) for x in (-.29,0,.29)]]),
    'revolving_door': (('회전문','revolving door'), [
        _cyl((0,0,.48),(.08,.08,.96),.7), _box((0,0,.48),(1,.08,.96),1.3),
        _box((0,0,.48),(.08,1,.96),1.25)]),
    'butterfly': (('나비','butterfly'), [
        _sphere((0,0,.42),(.16,.46,.37),.52),
        *[_sphere((x,0,.53),(.49,.81,.19),1.4) for x in (-.25,.25)]]),
    'swing_frame': (('그네 틀','swing frame'), [
        *[_box((x,y,.48),(.042,.042,.96),.63) for x in (-.46,.46) for y in (-.36,.36)],
        _box((0,0,.97),(1,.09,.07),.8)]),
    'swing_seat': (('그네 좌석','swing seat'), [
        _box((0,0,.065),(1,.86,.105)),
        *[_box((x,0,.54),(.035,.045,.92),.60) for x in (-.43,.43)]]),
    'seesaw_base': (('시소 받침','seesaw base'), [
        _box((0,0,.09),(1,.98,.16),.8), _box((0,0,.55),(.36,.56,.89),.7)]),
    'seesaw_board': (('시소 판','seesaw board'), [
        _box((0,0,.47),(1,.86,.72)), *[_box((x,0,.82),(.18,1,.31),1.2) for x in (-.41,.41)]]),
    'boat': (('보트','나룻배','rowboat','boat'), [
        _box((0,0,.20),(.70,.89,.36),.8),
        *[_box((x,0,.44),(.092,.92,.72)) for x in (-.40,.40)],
        *[_box((0,y,.48),(.74,.12,.13),1.23) for y in (-.28,.28)]]),
    'oar': (('노','노 젓기 도구','oar','paddle oar'), [
        _cyl((0,0,.43),(.26,.26,.86)), _box((0,0,.88),(1,.32,.24),.88)]),
    'fishing_rod': (('낚싯대','낚시대','fishing rod'), [
        _cyl((0,0,.51),(.59,.59,1)), _sphere((.30,0,.18),(.56,.58,.10),.55)]),
})

CATALOG.update({
    'toolbox': (('toolbox','tool case','공구통','공구 상자'), [
        _box((0, 0, .43), (1., 1., .86)), _box((0, 0, .88), (1., 1., .1), .70),
        _box((0, 0, .97), (.40, .16, .06), .6)]),
    'rolling_cart': (('카트', '운반대', '손수레', 'luggage cart', 'pushcart', 'trolley', 'cart'), [
        _box((0, 0, .30), (.94, .90, .12)),
        *[_sphere((x, y, .13), (.18, .22, .26), .55) for x in (-.37, .37) for y in (-.33, .33)],
        *[_box((x, -.42, .64), (.08, .08, .64)) for x in (-.36, .36)],
        _box((0, -.42, .95), (.79, .11, .1)),
    ]),
    'pedestal': (('받침대', '전시 받침', 'display plinth', 'pedestal', 'plinth'), [
        _box((0, 0, .95), (1, 1, .1)), _box((0, 0, .48), (.76, .76, .86)),
        _box((0, 0, .035), (1, 1, .07))]),
    'microphone_stand': (('마이크 스탠드', '마이크 받침대', 'microphone stand', 'mic stand'), [
        _cyl((0, 0, .045), (.92, .92, .09), .63),
        _cyl((0, 0, .47), (.07, .07, .87)),
        _sphere((0, .05, .93), (.14, .26, .14), 1.2),
    ]),
    'headphones': (('헤드폰', '헤드셋', 'headphones', 'headset'), [
        _box((0, 0, .89), (.82, .32, .16)),
        *[_box((x, 0, .64), (.16, .32, .48)) for x in (-.38, .38)],
        *[_sphere((x, 0, .27), (.31, .86, .54), .68) for x in (-.33, .33)],
    ]),
    'traffic_cone': (('원뿔 표지', '안전 콘', '라바콘', 'traffic cone', 'training cone'), [
        _box((0, 0, .05), (1., 1., .1), .65),
        *[_cyl((0, 0, z), (width, width, .18), shade) for z, width, shade in (
            (.18, .69, 1.), (.36, .56, 1.), (.54, .43, 1.3), (.72, .30, 1.), (.90, .18, 1.))],
    ]),
})
CATALOG['subway_seat'] = (('지하철 좌석','subway seat'), CATALOG['bench'][1])

def scene_prop_key(label):
    if isinstance(label, dict):
        if label.get('geometryRole') == 'region':
            return None
        if 'propType' in label:
            key = label['propType']
            return key if isinstance(key, str) and key in CATALOG else None
        label = label.get('label')
    return _catalog_key_for_label(str(label or '').casefold())


@lru_cache(maxsize=1024)
def _catalog_key_for_label(text):
    matches = []
    for key,(aliases, parts) in CATALOG.items():
        if key == 'book':
            aliases = (*aliases, '일기장','diary','notebook','journal')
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
        if key in ('walkway','sidewalk','subway_floor'):return 'floor'
        if key=='intersection_road':return 'road'
        if key=='lawn':return 'terrain'
        return key if key in ('stage','wall','stairs','ramp','window','door','fence','sliding_door') else None
    if isinstance(label, dict):
        if label.get('geometryRole') == 'region':
            return None
        if 'propType' in label:
            return label['propType'] if label['propType'] in ('floor','road','ceiling','terrain','room') else None
        label = label.get('label')
    text=str(label or '').casefold()
    for kind,pattern in (
        ('floor',r'\bfloor\b|\bground\b|바닥|지면|대청마루|목재\s*마루'),
        ('road',r'\broad(?:way)?\b|\bstreet\b|도로|차도'),
        ('ceiling',r'\bceiling\b|\broof\b|천장|지붕'),
        ('terrain',r'\bterrain\b|지형'),
        ('room',r'\b(?:classroom|room|studio|interior|apartment)\b|교실|거실|스튜디오|실내')):
        if re.search(pattern,text):return kind
    return None


def scene_prop_parts(label):
    key=scene_prop_key(label)
    if key == 'table' and isinstance(label, dict) and label.get('shape') == 'cylinder':
        return [_cyl((0,0,.78),(1,1,.12)), _cyl((0,0,.36),(.15,.15,.72)),
                _cyl((0,0,.035),(.47,.47,.07))]
    if key is not None:return CATALOG[key][1]
    environment=scene_environment_type(label)
    if environment in ('floor','road','ceiling','terrain'):
        return [_box((0,0,.5),(1,1,1))]
    if environment=='room':
        # Open blocking environment: a floor and a rear wall, never an enclosing cube.
        return [_box((0,0,.02),(1,1,.04)),_box((0,-.49,.5),(1,.02,1))]
    return None


def scene_support_part_indices(subject):
    parts=scene_prop_parts(subject)
    if scene_prop_key(subject) in ('chair','bench','subway_seat','sofa','bed','table','swivel_chair','treadmill','exercise_bench','driver_seat','nightstand') or scene_environment_type(subject)=='room':
        return [0]
    key=scene_prop_key(subject)
    if key == 'rolling_cart':return [0]
    if key=='fridge':return [6]
    if key=='sink':return [2,3]
    if key=='retail_shelf':return [2]
    if key=='plate':return [1]
    if not parts:return [0]
    top=max(p[1][2]+p[2][2]/2 for p in parts)
    return [i for i,p in enumerate(parts) if abs(p[1][2]+p[2][2]/2-top)<1e-6]


def scene_support_is_planar(subject):
    parts=scene_prop_parts(subject)
    if scene_prop_key(subject) == 'plate' or (scene_prop_key(subject) == 'table' and subject.get('shape') == 'cylinder'):
        return True
    return (all(parts[i][0]=='box' for i in scene_support_part_indices(subject)) if parts else subject.get('shape')=='box')


def scene_part_bounds(parts):
    return ([min(p[1][i]-p[2][i]/2 for p in parts) for i in range(3)],
            [max(p[1][i]+p[2][i]/2 for p in parts) for i in range(3)])


def scene_prop_frame(subject):
    """Transform catalog units into the base-root frame shared by Python and Blender."""
    parts = scene_prop_parts(subject) or [(subject.get('shape', 'box'), (0,0,.5), (1,1,1), 1)]
    low, high = scene_part_bounds(parts)
    factors = [1 / (b-a) for a,b in zip(low, high)] if subject.get('sizeMode') == 'dimensions' else [1,1,1]
    return parts, low[2], factors


def scene_prop_local_point(point, base, factors):
    return (point[0]*factors[0], point[1]*factors[1], (point[2]-base)*factors[2])


def scene_local_prop_parts(subject, geometry=None):
    parts, base, factors = geometry if geometry is not None else scene_prop_frame(subject)
    return [(shape, scene_prop_local_point(center,base,factors),
             tuple(n*f for n,f in zip(size,factors)), shade) for shape,center,size,shade in parts]


def scene_support_bounds(subject):
    parts=scene_local_prop_parts(subject)
    selected=[parts[i] for i in scene_support_part_indices(subject)]
    return scene_part_bounds(selected)


def is_display_prop(label):
    parts = scene_prop_parts(label)
    return parts is not None and any(parts == CATALOG[key][1] for key in ('display', 'monitor', 'blackboard'))


def scene_anchor_definitions(subject):
    """Catalog-owned local unit anchors, separate from visual support surfaces."""
    key=scene_prop_key(subject)
    anchors = {}
    if key=='car':
        anchors={'seat':[-.22,-.10,.42],'left_contact':[-.255,0,.80],
                 'right_contact':[-.185,0,.80],'camera':[-.22,.32,.86],
                 'passenger_camera':[.27,-.10,.86],'passenger_camera_low':[.27,-.10,.72],
                 'left_pedal':[-.28,.06,.27],'right_pedal':[-.16,.06,.27]}
    if key=='steering_wheel':
        anchors={'left_contact':[-.42,0,.50],'right_contact':[.42,0,.50]}
    if key=='pedal':
        anchors={'left_pedal':[0,0,1.],'right_pedal':[0,0,1.]}
    if key=='subway_strap':
        anchors={'grip':[0,0,.14]}
    if key=='bag':
        anchors={'carry_handle':[0,0,.99]}
    if key=='microphone':
        anchors={'vocal_grip':[0,0,.33]}
    if key=='basketball_hoop':
        anchors={'trajectory_target':[0,-.13,.80]}
    if anchors:
        _, base, factors = scene_prop_frame(subject)
        return {k:list(scene_prop_local_point(v,base,factors)) for k,v in anchors.items()}
    if key in ('chair','bench','subway_seat','sofa','bed','swivel_chair','driver_seat'):
        low,high=scene_support_bounds(subject)
        return {'seat':[(low[0]+high[0])/2,(low[1]+high[1])/2,high[2]]}
    return {}


def scene_terrain_height(subject, x, y, floor=0.):
    """Height of a registered staircase tread or ramp along its local +Y axis."""
    import math
    key=scene_prop_key(subject)
    if key not in ('stairs','ramp'):
        return floor
    sx,sy,sz=subject['size']
    dx,dy=x-subject['position'][0],y-subject['position'][1]
    yaw=math.radians(subject['yaw'])
    lx=(math.cos(yaw)*dx+math.sin(yaw)*dy)/sx
    ly=(-math.sin(yaw)*dx+math.cos(yaw)*dy)/sy
    if abs(lx)>.5+1e-8 or abs(ly)>.5+1e-8:
        return floor
    fraction=min(1.,max(0.,ly+.5))
    rise=fraction if key=='ramp' else min(5,int(fraction*5+1e-8)+1)/5
    return subject['position'][2]+rise*sz


def scene_terrain_foot_xy(subject, point, padding):
    """Keep the planted shoe on a tread instead of straddling a riser."""
    import math
    if scene_prop_key(subject)!='stairs':
        return point[:2]
    yaw=math.radians(subject['yaw'])
    ox,oy,_=subject['position']
    c,s=math.cos(yaw),math.sin(yaw)
    x,y=point[0]-ox,point[1]-oy
    if abs(c*x+s*y)>subject['size'][0]/2:
        return point[:2]
    local_y=-s*x+c*y
    half=subject['size'][1]/2
    tread=subject['size'][1]/5
    pad=min(padding,.49*tread)
    if -half<=local_y<=half:
        base=-half+min(4,int((local_y+half)/tread))*tread
        target=max(base+pad,min(base+tread-pad,local_y))
    elif -half-padding<local_y<-half:
        target=-half-padding
    else:
        return point[:2]
    shift=target-local_y
    return [point[0]-s*shift,point[1]+c*shift]
