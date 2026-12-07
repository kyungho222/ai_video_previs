"""Pure model-input section normalization; execution/source data are never changed."""
from copy import deepcopy


def project_direction_owners(common):
    """Assign source-backed duplicate findings to their existing direction owner.

    Work on a per-job copy. The caller retains the complete common selection,
    execution contract and diagnostic evidence; ambiguous findings stay intact.
    """
    result=deepcopy(common);changes=[];kept=[]
    actions=result.get('actions',[])
    scenes=(result.get('sceneFlow') or {}).get('scenes',[])
    for index,task in enumerate(result.get('unresolvedCore',[])):
        if not isinstance(task,dict) or task.get('completionTarget','final_video_model')!='final_video_model':
            kept.append(task);continue
        kind=task.get('kind');subjects=task.get('subjects',[]);destination=None
        if (kind=='contact' and set(task)<= {'kind','subjects','target','action','time','implementation','reason','completionTarget'}
                and task.get('reason')=='previs_contact_not_confirmed' and len(subjects)==1
                and task.get('implementation','unverified') in ('missing','mismatch','unverified','unknown')):
            matches=[i for i,a in enumerate(actions) if a.get('object')==subjects[0]
                and a.get('target')==task.get('target') and a.get('action')==task.get('action')
                and a.get('time')==task.get('time')]
            if len(matches)==1:
                action=actions[matches[0]];status=task.get('implementation','unverified')
                owned=action.get('completion',{})
                if 'previsContact' not in owned or owned['previsContact']==status:
                    action.setdefault('completion',{})['previsContact']=status
                    destination={'reason':'contact_owned_by_action','action':matches[0]}
        elif (kind=='action' and set(task)<= {'kind','subjects','value','detail','implementation','completionTarget'}
                and task.get('value') and isinstance(task.get('detail'),str)
                and task.get('implementation','unverified') in ('missing','mismatch','unverified','unknown')):
            matches=[i for i,a in enumerate(actions) if a.get('action')==task['value']
                and set(subjects)=={v for v in (a.get('object'),a.get('target')) if v}]
            if len(matches)==1:
                action=actions[matches[0]];owned=action.get('completion',{})
                payload={'intent':task['detail'],'previs':task.get('implementation','unverified')}
                if all(k not in owned or owned[k]==v for k,v in payload.items()):
                    action.setdefault('completion',{}).update(payload)
                    destination={'reason':'intent_owned_by_action','action':matches[0]}
        elif (kind=='scene_flow_endpoint_unconfirmed'
                and set(task)<= {'kind','scene','subject','target','status','reason','time','maximumError','completionTarget'}
                and task.get('status','unverified') in ('missing','mismatch','unverified','unknown')
                and type(task.get('scene')) is int and 0<=task['scene']<len(scenes)):
            scene=scenes[task['scene']];conditions=scene.get('conditions',[])
            matches=[c for c in conditions if c.get('object')==task.get('subject')
                and ('target' not in task or c.get('target')==task.get('target'))]
            if len(matches)==1 and task.get('reason') in (None,'ambiguous_flow_endpoint'):
                status=task.get('status','unverified')
                # Never downgrade an existing mismatch to a weaker uncertainty.
                if status=='mismatch' or matches[0].get('implementation') not in ('mismatch','missing'):
                    matches[0]['implementation']=status
                destination={'reason':'endpoint_owned_by_scene_flow','scene':task['scene']}
            elif (task.get('reason')=='explicit_discontinuity_requires_scene_transition'
                    and scene.get('mode') in ('location_change','time_jump')):
                owned=scene.setdefault('completion',{})
                if 'spaceTransition' not in owned or owned['spaceTransition']==task.get('status','unverified'):
                    owned['spaceTransition']=task.get('status','unverified')
                    destination={'reason':'transition_owned_by_scene_flow','scene':task['scene']}
        if destination:
            changes.append({'sourceIndex':index,**destination})
        else:kept.append(task)
    result['unresolvedCore']=kept
    return result,{'owners':{'actions':'key_actions','contacts':'key_actions',
        'sceneEndpoints':'scene_flow','camera':'camera','appearance':'appearance_timeline','dialogue':'voice_dialogue'},
        'changes':changes,'originalFindings':len(common.get('unresolvedCore',[])),
        'retainedUnresolvedFindings':len(kept),'originalPreserved':'selectedDirection',
        'additionalAiCalls':0}


def normalize_sections(sections):
    """Put the speech contract before visual prose without rewriting any source text."""
    names = [row['name'] for row in sections]
    if len(names) != len(set(names)):
        raise ValueError('Duplicate model prompt section names')
    priority = {'references': 0, 'voice_dialogue': 1, 'performance_notes': 2}
    return sorted(deepcopy(sections), key=lambda row: priority.get(row['name'], 3))


def cast_reference_summary(subjects, cast, bindings):
    """Distinguish registered characters from unverified execution-only human slots.

    Do not delete a role or infer an actor count from asset count. Unbound roles
    may be legitimate characters without assets and remain in execution data.
    """
    humans = {row['id'] for row in subjects if row.get('kind') == 'human'}
    characters = {row['character_id'] for row in cast}
    resolved = {ident for row in bindings if row.get('characterId') in characters
                for ident in row.get('objectIds', []) if ident in humans}
    unbound = sorted(humans - resolved)
    details = {'registeredCharacters': len(characters), 'boundExecutionHumans': sorted(resolved),
               'unboundExecutionHumans': unbound, 'executionHumanCandidates': len(humans),
               'sourceObjectsRemoved': False}
    if not unbound:
        text = (f'Cast: {len(humans)} people, including hidden/offscreen ones. '
                'Unresolved references use these slots; never add actors to resolve them.')
    else:
        text = (f'Registered characters: {len(characters)}; additional execution human slots are unverified. '
                'Use CAST ASSETS for registered roles. Keep source-required unbound roles; '
                'an unverified slot alone never authorizes another person, voice or narrator.')
    return text, details
