"""Conservative identity conflicts and uniquely determined local repairs; no AI calls."""
from copy import deepcopy
import re
from ai_video.video_higgsfield_jutsu.python_backend.assets.source_asset_identity import IDENTITY_POLICY


def _name(value):return ' '.join(str(value or '').casefold().split())


def _gender(text):
    text=str(text or '')
    # Negation, comparisons and mixed-person descriptions cannot establish a
    # single identity attribute. Never infer gender from a name or pixels.
    if re.search(r'\b(?:not|never|without|beside|behind|between|opposite|alongside|versus)\b|\bnext\s+to\b|\bin\s+front\s+of\b|아니|않|말고|옆|맞은편|뒤에|앞에',text,re.I):return None
    male=bool(re.search(r'\b(?:male|man|men|boy)\b|남성|남자|소년',text,re.I))
    female=bool(re.search(r'\b(?:female|woman|women|girl)\b|여성|여자|소녀',text,re.I))
    return ('male' if male else 'female') if male!=female else None


def _evidence(entity,assets,facts):
    fields=[('entity.label',entity.get('label')),('entity.appearance',entity.get('appearance'))]
    # Once independently source-owned, registration-time appearance hints must
    # not reintroduce scene/role guesses (also when source analysis abstains).
    for index,asset in enumerate(() if entity.get('identitySource')==IDENTITY_POLICY else assets):
        fields.extend((('asset.label',asset.get('label')),('asset.appearance',asset.get('appearance'))))
    names=[];genders=set();evidence=[]
    for field,value in fields:
        if not isinstance(value,str) or not value.strip():continue
        exact={r['key'] for r in facts if _name(r.get('label'))==_name(value)}
        if field.endswith('label') and exact:
            names.append(exact);evidence.append({'field':field,'value':value,'matchingKeys':sorted(exact)})
        # Prose may mention a different person. Only a leading self-description
        # can establish gender from appearance; labels remain explicit evidence.
        own_description=re.match(r'^\s*(?:(?:a|an|the)\s+)?(?:(?:young|adult|elderly|older)\s+)*(male|female|man|woman|boy|girl)\b',value,re.I)
        gender=_gender(value) if field.endswith('label') or own_description else None
        if gender:
            genders.add(gender);evidence.append({'field':field,'value':value,'explicitAttribute':gender})
    possible=set.intersection(*names) if names else None
    inconsistent=(bool(names) and not possible) or len(genders)>1
    if len(genders)==1:
        gender=next(iter(genders));matching={r['key'] for r in facts if _gender(r.get('label'))==gender}
        possible=(matching if possible is None else
                  {r['key'] for r in facts if r['key'] in possible and _gender(r.get('label')) in (None,gender)})
    return possible,genders,inconsistent,evidence


def _matching(options,forbidden=None):
    assigned={}
    def visit(actor,seen):
        for key in sorted(options[actor]):
            if (actor,key)==forbidden or key in seen:continue
            seen.add(key)
            if key not in assigned or visit(assigned[key],seen):
                assigned[key]=actor;return True
        return False
    if not all(visit(actor,set()) for actor in sorted(options,key=lambda a:len(options[a]))):return None
    return {actor:key for key,actor in assigned.items()}


def repair_identity_links(value,facts,assets,*,reserved_keys=(),_recheck=False):
    result=deepcopy(value);report={'status':'checked','checks':[],'detectedConflicts':[],
                                 'corrections':[],'remainingConflicts':[],'aiCalls':0}
    if not facts or not isinstance(result,dict) or not isinstance(result.get('entities'),list):
        report['status']='unavailable';return result,report
    by_key={r['key']:r for r in facts};pending={};locked=set(reserved_keys)
    for index,entity in enumerate(result['entities']):
        if not isinstance(entity,dict):continue
        key=entity.get('layoutEntityKey')
        if key not in by_key:continue
        registered=[assets[i-1] for i in entity.get('assetIndices',[]) if type(i) is int and 1<=i<=len(assets)]
        if not registered or any(a.get('role') in ('background','environment') for a in registered):continue
        kind=by_key[key]['kind'];compatible=[r for r in facts if r['kind']==kind]
        possible,genders,inconsistent,evidence=_evidence(entity,registered,compatible)
        selected_gender=_gender(by_key[key].get('label'))
        named=[set(e['matchingKeys']) for e in evidence if 'matchingKeys' in e]
        name_conflict=bool(named) and key not in set.intersection(*named)
        conflict=(inconsistent or name_conflict or
                  (selected_gender is not None and len(genders)==1 and selected_gender not in genders))
        if not conflict:
            locked.add(key)
            report['checks'].append({'entityId':entity.get('id'),'key':key,
                                    'status':'compatible' if possible is not None and key in possible else 'insufficient_evidence'})
            continue
        issue={'reason':'layout_identity_conflict','code':'asset_actor_identity_conflict','entityId':entity.get('id'),
               'assetIndices':entity.get('assetIndices',[]),'layoutEntityKey':key,'selectedLabel':by_key[key].get('label'),
               'candidateKeys':sorted(possible or []),'evidence':evidence}
        report['detectedConflicts'].append(issue)
        if inconsistent or entity.get('frameSource')=='blender' or any(a.get('sourceObjectId') for a in registered):
            locked.add(key);issue['repairStatus']='conflicting_evidence_or_confirmed_native_link'
            report['remainingConflicts'].append(issue)
        else:pending[index]=(set(possible or []),issue)
    # Solve independent candidate groups. Apply an edge only when removing it
    # makes a complete assignment impossible: ordering never breaks a tie.
    options={i:keys-locked for i,(keys,_) in pending.items()};unvisited=set(options)
    while unvisited:
        component={min(unvisited)};keys=set(options[next(iter(component))])
        while True:
            expanded=component|{i for i in unvisited if options[i]&keys}
            if expanded==component:break
            component=expanded;keys=set().union(*(options[i] for i in component))
        unvisited-=component;group={i:options[i] for i in component};matched=_matching(group)
        for index in sorted(component):
            entity=result['entities'][index];issue=pending[index][1]
            target=matched.get(index) if matched is not None else None
            if target is not None and _matching(group,forbidden=(index,target)) is None and not _recheck:
                before=entity['layoutEntityKey'];entity['layoutEntityKey']=target
                report['corrections'].append({'reason':'unique_identity_assignment','entityId':entity.get('id'),
                    'assetIndices':entity.get('assetIndices',[]),'before':before,'after':target,'evidence':issue['evidence']})
            else:
                issue['repairStatus']='no_unique_unoccupied_assignment'
                report['remainingConflicts'].append(issue)
    if report['corrections'] and not _recheck:
        _,checked=repair_identity_links(result,facts,assets,reserved_keys=reserved_keys,_recheck=True)
        report['remainingConflicts']=checked['remainingConflicts']
        report['checks']=checked['checks']
        report['revalidation']={'status':'warning' if checked['remainingConflicts'] else 'passed','scope':'identity_links'}
    report['status']='warning' if report['remainingConflicts'] else 'corrected' if report['corrections'] else 'checked'
    return result,report
