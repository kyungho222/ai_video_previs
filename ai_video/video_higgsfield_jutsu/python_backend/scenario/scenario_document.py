"""Compact narrative JSON and its editable scene-card projection."""
from copy import deepcopy


def _object(properties):
    return {'type':'object','properties':properties,'required':list(properties),'additionalProperties':False}


TEXT = {'type':'string'}
SCENE_FIELDS = ('title','action','camera','sound','dialogue')
SCENARIO_SCHEMA = _object({'title':TEXT,'summary':TEXT,'common':TEXT,
    'scenes':{'type':'array','items':_object(dict.fromkeys(SCENE_FIELDS,TEXT))}})


def normalize_document(raw, *, source='', require_scene_count=False):
    if not isinstance(raw,dict):raise ValueError('시나리오는 JSON 객체여야 합니다.')
    result={};audit={'changes':[],'aiCalls':0}
    def text(row,key,path,*,required=False):
        value=row.get(key,'')
        if not isinstance(value,str):raise ValueError(path+': 문자열이어야 합니다.')
        normalized=value.strip()
        if required and not normalized:raise ValueError(path+': 내용이 필요합니다.')
        if value!=normalized:audit['changes'].append({'path':path,'before':value,'after':normalized,'reason':'trim_outer_whitespace'})
        return normalized
    for key in ('title','summary','common'):
        result[key]=text(raw,key,'$.'+key,required=key in ('title','summary'))
    scenes=raw.get('scenes')
    if not isinstance(scenes,list) or not scenes:raise ValueError('시나리오 씬 목록이 필요합니다.')
    if require_scene_count and len(scenes) not in (3,4):raise ValueError('완성된 씬 3~4개가 필요합니다.')
    result['scenes']=[]
    for index,scene in enumerate(scenes):
        if not isinstance(scene,dict):raise ValueError(f'scenes[{index}]: JSON 객체여야 합니다.')
        result['scenes'].append({key:text(scene,key,f'scenes[{index}].{key}',required=key in ('title','action','camera')) for key in SCENE_FIELDS})
    return result,audit


def project_scenes(document):
    # Shared setting/continuity stays outside all cards. Never synthesize IDs,
    # object types, unresolved questions or separate execution-design fields.
    return [{'title':row['title'],'prompt':'\n'.join(label+': '+row[key] for key,label in
             [('action','행동'),('camera','카메라'),('sound','사운드'),('dialogue','대사')] if row.get(key))}
            for row in document['scenes']]


def update_document(record):
    """Free-text edits remain literal; no hidden interpretation or edit AI."""
    previous=record.get('scenario')
    if not isinstance(previous,dict):return
    old_cards=project_scenes(previous)
    edited=[]
    for card in record['scenes']:
        matches=[i for i,old in enumerate(old_cards) if old==card]
        if len(matches)==1:
            edited.append(deepcopy(previous['scenes'][matches[0]]))
        else:
            edited.append({'title':card['title'],'action':card['prompt'],'camera':'','sound':'','dialogue':''})
    record['scenario']={'title':record['title'],'summary':record['summary'],'common':record.get('common',''),'scenes':edited}
