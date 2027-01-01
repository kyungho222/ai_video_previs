"""Coordinate-only relative constraints; unsupported relations fail explicitly."""
from copy import deepcopy
from itertools import combinations
import math
import re
from ..resources.scene_props import CATALOG, scene_anchor_definitions, scene_prop_key, scene_prop_parts, scene_support_bounds
from ..resources.scene_motion import initial_posture_action, _scene_rotate_xy
from .scene_source_patterns import REAR_WALL_SOURCE

class RelationError(ValueError):
    pass

_PLACEMENT_RELEASE = re.compile(r'내려놓|놓으|놓는|올려두|얹|\b(?:puts?|putting|places?|placed|placing|set(?:s|ting)?\s+down)\b',re.I)

_RELATIONS = {'left_of': (0, -1), 'right_of': (0, 1), 'behind': (1, -1), 'in_front_of': (1, 1)}


def source_has_coordinates(quote, position, source):
    """A source quotation is not evidence of arbitrary model-authored numbers."""
    if not isinstance(quote,str) or not quote.strip() or quote not in str(source):return False
    number=r'(-?\d+(?:\.\d+)?)'
    triples=re.findall(r'[\[(]\s*'+number+r'\s*,\s*'+number+r'\s*,\s*'+number+r'\s*[\])]',quote)
    named=re.search(r'\bx\s*[:=]\s*'+number+r'.*?\by\s*[:=]\s*'+number+r'.*?\bz\s*[:=]\s*'+number,quote,re.I)
    if named:triples.append(named.groups())
    return any(all(abs(float(a)-b)<1e-6 for a,b in zip(values,position)) for values in triples)


def _source_prop_manipulation(text, prop, *, handheld=False):
    """A verb elsewhere in a card is not manipulation evidence for this item."""
    label=prop.get('label','')
    if not isinstance(label,str) or not label.strip():return False
    from ..resources.scene_props import scene_prop_key
    key=scene_prop_key(label)
    names=[label,*CATALOG[key][0]] if key else [label]
    noun='(?:'+'|'.join(r'\s*'.join(re.escape(part) for part in name.split()) for name in names)+')'
    verbs=r'잡|쥐|들어|들고|든(?:\s|채|다)|들려' if handheld else r'잡|쥐|들어|들고|든(?:\s|채|다)|들려|깎|마신|마시|넣|놓|올려두|얹'
    for match in re.finditer(noun+r'(?:을|를)\s*([^.!?\n]{0,100})',str(text),re.I):
        tail=match[1];verb=re.search(verbs,tail)
        if verb and not re.search(r'바라|쳐다|응시|(?:을|를)\s',tail[:verb.start()]):return True
    if re.search(noun+r'(?:이|가)\s*(?:손에\s*)?(?:들려|쥐어져)\s*있',str(text),re.I):return True
    if not handheld and re.search(noun+r'(?:으)?로\s*(?:쓸|닦|깎|문질|저어)',str(text),re.I):return True
    english='hold|lift|grasp' if handheld else 'hold|lift|grasp|carve|put|place|insert|drink'
    return bool(re.search(r'\b(?:'+english+r')\w*\s+'
        +r'(?:(?:a|an|the|small|up|down)\s+){0,3}'+noun+r'\b',str(text),re.I))


def repair_manipulation_roles(direction, source, *, diagnostics=None):
    """Recover manipulation references from unique source and ownership evidence."""
    from .scene_intent import source_scene_sections
    from ..scenario.contract import scene_directive
    from ..assets.asset_object_bindings import character_role_terms
    from .scene_execution_links import _mentions_entity
    from .scene_contract import action_channel
    from ..previs.previs_diagnostics import record_recovery_decision
    result = deepcopy(direction); changes = []; prior = []
    objects = {s['id']: s for s in result.get('subjects', [])}
    people = [s for s in objects.values() if s.get('kind') == 'human']
    positions = {s['id']: s.get('position') for s in people}
    yaws = {s['id']: s.get('yaw', 0) for s in people}
    sections = source_scene_sections(source)
    for index, beat in enumerate(result.get('beats', [])):
        card = beat.get('card', index)
        context = sections[card]['text'] if type(card) is int and 0 <= card < len(sections) else (source if not sections else '')
        lines = []; action_scope = True
        for line in str(context).splitlines():
            directive = scene_directive(line.strip())
            if directive: action_scope = directive[0] == 'action'
            if action_scope and not re.match(r'^\s*(?:장면|scene|shot)\s*\d+', line, re.I): lines.append(line)
        quote = '\n'.join(lines).strip()
        named = {s['id'] for s in people if _mentions_entity(quote, s)}
        terms = character_role_terms(quote)
        actors = named or {s['id'] for s in people
            if character_role_terms(s.get('label', '') + ' ' + s['id'])
            and character_role_terms(s.get('label', '') + ' ' + s['id']) <= terms}
        def decision(phase,slot,status,reason,**details):
            if diagnostics is not None:
                start=str(source).find(quote) if quote else -1
                record_recovery_decision(diagnostics,{'phase':phase,'path':f'beats[{index}].actions[{slot}]',
                    'sourceCard':card,'status':status,'reason':reason,'actorCandidates':sorted(actors),
                    'sourceSpan':[start,start+len(quote)] if start>=0 else None,**details})
        actions=beat.get('actions',[]);removed=set()
        # A placement needs one manipulated item and a different destination.
        speakers = {row['subject'] for row in actions if row.get('action') == 'speak'
                    and isinstance(row.get('subject'), str) and objects.get(row['subject'], {}).get('kind') == 'human'}
        for slot, command in enumerate(actions):
            actor, item, surface = (command.get(key) for key in ('subject', 'interactionTarget', 'releaseTarget'))
            if not isinstance(actor, str) or objects.get(actor, {}).get('kind') != 'human':
                continue
            if command.get('target') is None and command.get('action') == 'listen':
                partners = speakers - {actor}
                if len(partners) == 1:
                    speaker = next(iter(partners))
                    command['target'] = speaker
                    changes.append({'beat': index, 'subject': actor, 'target': speaker,
                                    'reason': 'unique_beat_speaker_for_listener'})
            if (command.get('target') is not None or command.get('action') != 'hold'
                    or command.get('ownership') != 'release' or item == surface
                    or not isinstance(item, str) or not isinstance(surface, str)
                    or objects.get(item, {}).get('kind') != 'prop'
                    or objects.get(surface, {}).get('kind') != 'prop'):
                continue
            links = [link for link in result.get('initialOwnership', []) or [] if link.get('prop') == item]
            if any(link.get('owner') != actor or command.get('hand') not in (None, link.get('hand')) for link in links):
                continue
            # An ownership transition cannot overwrite another actor's established grip.
            if any(row.get('target') == item and row.get('action') == 'hold'
                   and row.get('subject') != actor and row.get('ownership') != 'release'
                   for row in [*prior, *actions[:slot]]):
                continue
            before = deepcopy(command)
            command.update(target=item, interactionTarget=None)
            changes.append({'beat': index, 'subject': actor, 'prop': item, 'before': before,
                            'after': deepcopy(command), 'reason': 'placement_uses_manipulated_prop'})
        transfer_lines=[line for line in lines if re.search(
            r'건네|건넨|건넬|전달|\b(?:hands?|handed|handling)\b.*\b(?:to|over)\b|\bpasses?\b.*\bto\b',
            line,re.I) and not re.search(r'않|금지|\b(?:not|never)\b',line,re.I)]
        for slot,donor in enumerate(actions):
            owner,recipient=donor.get('subject'),donor.get('target')
            if (owner==recipient or owner not in actors or recipient not in actors
                    or donor.get('action') not in ('hold','reach')
                    or donor.get('ownership') not in ('release','transfer')
                    or donor.get('releaseTarget') not in (recipient,None)):
                continue
            props=set()
            for link in result.get('initialOwnership',[]) or []:
                prop=link.get('prop')
                item=objects.get(prop,{})
                evidence=link.get('evidence')
                if (link.get('owner')==owner and item.get('kind')=='prop'
                        and link.get('hand') in ('left','right') and evidence and evidence in str(source)
                        and any(_mentions_entity(line,item) for line in transfer_lines)
                        and not any(a.get('target')==prop and a.get('ownership') in ('release','transfer') for a in prior)):
                    props.add(prop)
            if len(props)!=1:
                continue
            prop=next(iter(props))
            receivers=[a for a in actions if a.get('subject')!=owner
                       and objects.get(a.get('subject'),{}).get('kind')=='human'
                       and a.get('action') in ('hold','reach')
                       and (a.get('target')==prop or a.get('action')=='reach' and a.get('target')==owner)
                       and a.get('ownership') in (None,'keep','transfer')]
            if (len(receivers)!=1 or receivers[0].get('subject')!=recipient
                    or receivers[0].get('releaseTarget') not in (None,owner,prop)):
                continue
            before=deepcopy(donor)
            donor.update(target=prop,releaseTarget=None)
            changes.append({'beat':index,'subject':owner,'recipient':recipient,'prop':prop,
                            'before':before,'after':deepcopy(donor),'sourceQuote':quote,
                            'reason':'handover_uses_held_prop_as_target'})
            decision('handover',slot,'applied','handover_uses_held_prop_as_target',actor=owner,objectId=prop)
        # Some responses describe one manipulation twice: an actor command with
        # no item, followed by the item's own hold command. Pair only matching
        # structured commands and literal source evidence, never array order alone.
        for ai,action in enumerate(actions):
            prop=action.get('subject')
            if objects.get(prop,{}).get('kind')!='prop' or action.get('action') not in ('hold','reach'):continue
            checks={'targetAbsent':action.get('target') is None,'motionAbsent':action.get('motion') is None,
                'uniqueSourceActor':len(actors)==1,'literalContext':bool(quote) and quote in str(source),
                'propMentioned':bool(quote) and _mentions_entity(quote,objects[prop]),
                'noExplicitCoordinates':not source_has_coordinates(quote,action.get('position') or [],source),
                'noProhibition':not bool(re.search(r'(?:잡|쥐|들|깎|쓸|마시|넣|놓|올려두|얹)[^.!?\n]{0,20}(?:않|말아|금지|안\s*(?:된|되))|\b(?:do\s+not|never)\b',quote,re.I))}
            if not all(checks.values()):
                decision('paired',ai,'skipped','eligibility_failed',checks=checks,objectId=prop)
                continue
            owner=next(iter(actors));destination=action.get('releaseTarget')
            pairs=[(i,a) for i,a in enumerate(actions[:ai]) if i not in removed
                and a.get('subject')==owner and a.get('action') in ('reach','hold')
                and a.get('target') in (None,prop,destination)
                and a.get('position')==action.get('position') and a.get('yaw',0)==action.get('yaw',0)
                and a.get('hand')==action.get('hand') and a.get('hand') in ('left','right')
                and a.get('motion') is None
                and (a.get('ownership')==action.get('ownership') or a.get('action')=='reach' and a.get('ownership') is None)
                and a.get('releaseTarget')==destination]
            if len(pairs)!=1:
                decision('paired',ai,'skipped','matching_actor_command_not_unique',objectId=prop,pairCount=len(pairs),
                    actorCommands=[{'index':i,**{k:a.get(k) for k in ('action','target','position','yaw','hand','ownership','releaseTarget')}}
                                   for i,a in enumerate(actions[:ai]) if a.get('subject')==owner and a.get('action') in ('hold','reach')])
                continue
            pi,pair=pairs[0]
            links=[r for r in result.get('initialOwnership',[]) if r.get('prop')==prop]
            if links and (len(links)!=1 or links[0].get('owner')!=owner or not links[0].get('evidence')
                          or links[0]['evidence'] not in str(source)):
                decision('paired',ai,'skipped','ownership_evidence_conflict',ownershipLinks=links);continue
            if any(a.get('ownership') in ('release','transfer') and prop in (a.get('subject'),a.get('target')) for a in prior):
                decision('paired',ai,'skipped','prior_release_or_transfer');continue
            hand_scope='\n'.join(sentence for sentence in re.split(r'[.!?\n]+',quote)
                                 if _mentions_entity(sentence,objects[prop]))
            explicit={h for h,pattern in [('left',r'왼손|왼팔|\bleft\s+(?:hand|arm)\b'),('right',r'오른손|오른팔|\bright\s+(?:hand|arm)\b')]
                      if re.search(pattern,hand_scope,re.I)}
            both=bool(re.search(r'양손|두\s*손|\bboth\s+hands\b',hand_scope,re.I))
            if not both and re.search(r'양손|두\s*손|\bboth\s+hands\b',quote,re.I):
                decision('paired',ai,'skipped','bimanual_scope_unresolved');continue
            if explicit and explicit!={pair['hand']}:
                decision('paired',ai,'skipped','explicit_hand_conflict',expectedHands=sorted(explicit),actualHand=pair['hand']);continue
            if links and links[0].get('hand')!=pair['hand'] and not both:
                decision('paired',ai,'skipped','ownership_hand_conflict',expectedHand=links[0].get('hand'),actualHand=pair['hand']);continue
            if not (_source_prop_manipulation(quote,objects[prop]) or links and
                    _source_prop_manipulation(links[0]['evidence'],objects[prop])):
                decision('paired',ai,'skipped','prop_manipulation_source_missing');continue
            if destination is not None:
                if (objects.get(destination,{}).get('kind')!='prop' or destination==prop
                        or action.get('ownership')!='release' or not any(
                            _mentions_entity(sentence,objects[prop]) and _mentions_entity(sentence,objects[destination])
                            and _PLACEMENT_RELEASE.search(sentence) for sentence in re.split(r'[.!?\n]+',quote))):
                    decision('paired',ai,'skipped','release_destination_or_source_invalid',releaseTarget=destination,ownership=action.get('ownership'));continue
            elif action.get('ownership') in ('release','transfer'):
                decision('paired',ai,'skipped','release_destination_missing');continue
            if not isinstance(positions.get(owner),list) or len(positions[owner])!=3:
                decision('paired',ai,'skipped','actor_root_missing');continue
            before=deepcopy([pair,action])
            # A same-action pair is redundant only if every other execution
            # field agrees. Different metadata must not disappear in a merge.
            ignored={'subject','target','position','yaw'}
            merge=pair.get('action')==action.get('action') and all(
                pair.get(k)==action.get(k) for k in set(pair)|set(action) if k not in ignored)
            if pair.get('action')==action.get('action') and not merge:
                decision('paired',ai,'skipped','nonidentical_execution_metadata');continue
            pair.update(target=prop,position=positions[owner][:],yaw=yaws[owner])
            if merge:removed.add(ai)
            else:action.update(subject=owner,target=prop,position=positions[owner][:],yaw=yaws[owner])
            changes.append({'beat':index,'subject':owner,'prop':prop,'before':before,
                'after':deepcopy([pair] if merge else [pair,action]),'sourceQuote':quote,
                'reason':'source_backed_paired_manipulation','mergedDuplicate':merge})
            decision('paired',ai,'applied','source_backed_paired_manipulation',actor=owner,objectId=prop,pairIndex=pi,mergedDuplicate=merge)
            if both:changes.append({'beat':index,'subject':owner,'target':prop,
                'requestedHands':['left','right'],'sourceQuote':quote,'status':'unverified',
                'reason':'bimanual_grip_not_measured','implementation':'single_grip_proxy'})
        if removed:beat['actions']=[a for i,a in enumerate(actions) if i not in removed]
        for action in beat.get('actions',[]):
            actor=action.get('subject');motion=action.get('motion') or {};evidence=motion.get('evidence') or ''
            if (actor in actors and action.get('action')=='move' and motion.get('reference')=='absolute'
                    and motion.get('distance')==0 and evidence.strip() and evidence in str(source)
                    and re.search(r'(?:으)?로\s*(?:쓸|닦|깎|문질|저어)|\b(?:sweep|wipe|scrub|stir)\w*',evidence,re.I)
                    and not re.search(r'이동|걸어|걷|다가|전진|후진|\b(?:walk|run|approach|travel|step)\b',quote,re.I)
                    and not source_has_coordinates(quote,action.get('position') or [],source)
                    and isinstance(positions.get(actor),list) and action.get('position')!=positions[actor]):
                before=deepcopy(action)
                action.update(position=positions[actor][:],yaw=yaws[actor])
                changes.append({'beat':index,'subject':actor,'before':before,'after':deepcopy(action),
                    'sourceQuote':evidence,'reason':'source_tool_motion_keeps_root','status':'unverified',
                    'implementation':'stationary_tool_use_proxy'})
        continuity_removed=set()
        for slot,action in enumerate(beat.get('actions', [])):
            prop = action.get('subject'); previous = prior[:]; prior.append(action)
            if objects.get(prop, {}).get('kind') != 'prop' or action.get('action') not in ('hold', 'reach'):continue
            links = [r for r in result.get('initialOwnership', []) if r.get('prop') == prop]
            recorded_owner = links[0].get('owner') if len(links) == 1 else None
            if (isinstance(recorded_owner, str) and recorded_owner in positions
                    and action.get('action') == 'hold' and action.get('target') is None
                    and action.get('ownership') in (None, 'keep') and not action.get('motion')
                    and action.get('hand') in (None, links[0].get('hand'))
                    and all(action.get(key) is None for key in
                            ('position', 'handPosition', 'releaseTarget', 'interactionTarget'))
                    and isinstance((evidence := links[0].get('evidence')), str) and evidence.strip()
                    and evidence in str(source) and _mentions_entity(evidence,objects[recorded_owner])
                    and _mentions_entity(evidence,objects[prop])
                    and not any(r.get('ownership') in ('release','transfer') and prop in (r.get('subject'),r.get('target'))
                                for r in previous)):
                # The pre-existing grip already executes a plain keep command.
                # Retain the ownership, without starting a duplicate hand action.
                continuity_removed.add(id(action))
                changes.append({'beat':index,'subject':recorded_owner,'prop':prop,'before':deepcopy(action),
                                'after':None,'sourceQuote':evidence,'reason':'redundant_owned_prop_hold'})
                decision('unpaired',slot,'applied','redundant_owned_prop_hold',actor=recorded_owner,objectId=prop)
                continue
            checks={'targetAbsent':action.get('target') is None,'uniqueSourceActor':len(actors)==1,
                'literalContext':bool(quote) and quote in str(source),'propMentioned':bool(quote) and _mentions_entity(quote,objects[prop]),
                'motionAbsent':action.get('motion') is None,
                'noBimanualOrProhibition':not bool(re.search(r'양손|두\s*손|\bboth\s+hands\b|(?:잡|쥐|들|마시|넣|놓)[^.!?\n]{0,20}(?:않|말아|금지|안\s*(?:된|되))|\b(?:do\s+not|never)\s+(?:hold|grasp|put|place|insert)',quote,re.I)),
                'manipulationVerbPresent':bool(re.search(r'잡|쥐|들어|들고|든\s*채|들려|마신|마시|넣|놓|\b(?:hold|pick|grasp|put|place|insert|drink)\w*',quote,re.I)),
                'noExplicitCoordinates':not source_has_coordinates(quote,action.get('position') or [],source)}
            if not all(checks.values()):
                decision('unpaired',slot,'skipped','eligibility_failed',objectId=prop,checks=checks)
                continue
            owner = next(iter(actors))
            if any(a.get('subject')==owner and a.get('action') in ('reach','hold')
                   and (a.get('target') is None or a.get('target')!=prop
                        and a.get('position')==action.get('position') and a.get('hand')==action.get('hand'))
                   for a in beat.get('actions',[]) if a is not action):
                decision('unpaired',slot,'skipped','unmatched_actor_item_command');continue
            reaches = [r for r in previous if r in beat.get('actions', []) and r.get('subject') == owner
                       and r.get('action') in ('reach', 'hold') and r.get('target') == prop]
            if any(r.get('ownership') in ('release', 'transfer') and prop in (r.get('subject'), r.get('target')) for r in previous):
                decision('unpaired',slot,'skipped','prior_release_or_transfer');continue
            if links and (len(links) != 1 or links[0].get('owner') != owner
                    or not links[0].get('evidence') or links[0]['evidence'] not in str(source)):
                decision('unpaired',slot,'skipped','ownership_evidence_conflict',ownershipLinks=links);continue
            prop_sentences=[s for s in re.split(r'[.!?\n]+',quote) if _mentions_entity(s,objects[prop])]
            stated_hands={h for h,pattern in [('left',r'왼손|왼팔|\bleft\s+(?:hand|arm)\b'),
                ('right',r'오른손|오른팔|\bright\s+(?:hand|arm)\b')]
                if any(re.search(pattern,s,re.I) for s in prop_sentences)}
            if stated_hands and stated_hands!={action.get('hand')}:
                decision('unpaired',slot,'skipped','explicit_hand_conflict',expectedHands=sorted(stated_hands),actualHand=action.get('hand'));continue
            if any(_PLACEMENT_RELEASE.search(s) for s in prop_sentences) and action.get('ownership') not in ('release','transfer'):
                decision('unpaired',slot,'skipped','source_releases_this_prop');continue
            if (links and action.get('action')=='hold' and action.get('ownership')=='keep' and action.get('hand')==links[0].get('hand')
                    and not any(re.search(r'들어\s*올|들어\s*내|높이|옮기|건네|전달|\b(?:lift|raise|move|handover)\w*',s,re.I) for s in prop_sentences)):
                continuity_removed.add(id(action))
                changes.append({'beat':index,'subject':owner,'prop':prop,'hand':links[0]['hand'],
                    'before':deepcopy(action),'after':None,'sourceQuote':quote,
                    'reason':'owned_prop_continuity_retained','implementation':'existing_ownership_continuity_only',
                    'status':'unverified'})
                decision('unpaired',slot,'applied','owned_prop_continuity_retained',actor=owner,objectId=prop,hand=links[0]['hand'])
                continue
            hands = {r.get('hand') for r in (links or reaches) if r.get('hand') in ('left', 'right')}
            source_grip=_source_prop_manipulation(quote,objects[prop],handheld=True)
            if not links and not reaches and source_grip:
                grip_targets=[s['id'] for s in objects.values() if s.get('kind')=='prop'
                              and _source_prop_manipulation(quote,s,handheld=True)]
                if grip_targets==[prop] and action.get('hand') in ('left','right'):hands={action['hand']}
            explicit = {hand for hand, pattern in [('right', r'오른손|오른팔|\bright\s+(?:hand|arm)\b'),
                         ('left', r'왼손|왼팔|\bleft\s+(?:hand|arm)\b')] if re.search(pattern, quote, re.I)}
            if (not links and not reaches and not source_grip) or len(hands) != 1 or explicit and explicit != hands:
                decision('unpaired',slot,'skipped','grip_or_hand_evidence_unresolved',sourceGrip=source_grip,
                    ownershipLinkCount=len(links),priorReachCount=len(reaches),candidateHands=sorted(hands),expectedHands=sorted(explicit));continue
            hand = next(iter(hands)); destination = action.get('releaseTarget')
            ownership = action.get('ownership')
            if destination is not None:
                if (objects.get(destination, {}).get('kind') != 'prop' or destination == prop
                        or ownership not in ('release', 'transfer') or not _mentions_entity(quote, objects[destination])
                        or not any(_mentions_entity(sentence, objects[prop])
                                   and _mentions_entity(sentence, objects[destination])
                                   and re.search(r'넣|놓|\b(?:put|place|insert|set\s+down)\w*', sentence, re.I)
                                   for sentence in re.split(r'[.!?\n]+', quote))):
                    decision('unpaired',slot,'skipped','release_destination_or_source_invalid',releaseTarget=destination,ownership=ownership);continue
                ownership = 'release'  # Placing in/on a container is not transfer to a person.
            elif ownership in ('release', 'transfer'):
                decision('unpaired',slot,'skipped','release_destination_missing');continue
            if not isinstance(positions.get(owner), list) or len(positions[owner]) != 3:
                decision('unpaired',slot,'skipped','actor_root_missing');continue
            before = deepcopy(action)
            action.update(subject=owner, target=prop, position=positions[owner][:], yaw=yaws[owner], hand=hand,
                          ownership=ownership)
            changes.append({'beat':index, 'subject':owner, 'before':before, 'after':deepcopy(action),
                            'sourceQuote':quote, 'reason':'source_backed_manipulation_roles_recovered'})
            decision('unpaired',slot,'applied','source_backed_manipulation_roles_recovered',actor=owner,objectId=prop,hand=hand)
        if continuity_removed:beat['actions']=[a for a in beat['actions'] if id(a) not in continuity_removed]
        for action in beat.get('actions', []):
            if action.get('subject') in positions and action_channel(action.get('action'), action.get('bodyPart')) in ('movement', 'posture'):
                positions[action['subject']] = action.get('position')
                yaws[action['subject']] = action.get('yaw', yaws[action['subject']])
    kept=[]
    for relation in result.get('relations',[]):
        prop,owner=relation.get('subject'),relation.get('target')
        relation_kind=relation.get('kind')
        if relation_kind in ('hold','holds','holding'):
            owner,prop=prop,owner
        links=[l for l in result.get('initialOwnership',[]) if l.get('prop')==prop and l.get('owner')==owner]
        if (relation_kind in ('held_by','hold','holds','holding') and relation.get('scope')=='initial'
                and objects.get(prop,{}).get('kind')=='prop' and objects.get(owner,{}).get('kind')=='human'
                and links and all(l.get('hand') in ('left','right') for l in links)
                and relation.get('evidence') and relation['evidence'] in str(source)
                and all(l.get('evidence') and l['evidence'] in str(source) for l in links)
                and relation.get('referenceFrame','world')=='world' and relation.get('distance') is None
                and not set(relation)-{'subject','target','kind','scope','evidence','referenceFrame','distance'}):
            changes.append({'before':deepcopy(relation),'after':None,'sourceQuote':relation['evidence'],
                'reason':'redundant_initial_held_by_ownership','prop':prop,'subject':owner})
        else:kept.append(relation)
    if 'relations' in result:result['relations']=kept
    return result, changes


def repair_authored_destinations(direction, source):
    """Replace only a contradictory no-op with a unique source-named target."""
    from .scene_execution_links import _mentions_entity
    from .scene_contract import DESTINATION_PROP_ACTIONS, action_channel
    from .scene_intent import source_scene_sections
    from ..scenario.contract import scene_directive
    result,changes=repair_manipulation_roles(direction,source)
    subject_ids = {row['id'] for row in result.get('subjects', [])}
    for beat_index, beat in enumerate(result.get('beats', [])):
        for action_index, action in enumerate(beat.get('actions', [])):
            target = action.get('target')
            if (isinstance(target, str) and target in subject_ids and action.get('interactionTarget') == target
                    and action.get('action') not in (*DESTINATION_PROP_ACTIONS, 'show_phone')):
                action['interactionTarget'] = None
                changes.append({'path': f'beats[{beat_index}].actions[{action_index}].interactionTarget',
                                'before': target, 'after': None, 'reason': 'duplicate_primary_action_target'})
    objects={s['id']:s for s in result.get('subjects',[])}
    origins={key:s['position'][:] for key,s in objects.items()}
    yaws={key:s.get('yaw',0) for key,s in objects.items()}
    previous_actions=[]
    sections=source_scene_sections(source)
    for index,beat in enumerate(result.get('beats',[])):
        card=beat.get('card',index)
        action_lines=[directive[1] for line in sections[card]['text'].splitlines()
                      if (directive:=scene_directive(re.sub(r'^\s*[-*]\s+', '', line))) and directive[0]=='action'
                      ] if type(card) is int and 0<=card<len(sections) else []
        redundant=set()
        for slot,command in enumerate(beat.get('actions',[])):
            prop=command.get('subject');destination=command.get('releaseTarget')
            links=[l for l in result.get('initialOwnership',[]) if l.get('prop')==prop]
            owners={l.get('owner') for l in links};motion=command.get('motion') or {};evidence=motion.get('evidence') or ''
            if (objects.get(prop,{}).get('kind')!='prop' or command.get('action')!='move'
                    or command.get('ownership')!='release' or destination!=command.get('target')
                    or destination==prop or objects.get(destination,{}).get('kind')!='prop'
                    or len(owners)!=1 or not links or not all(l.get('hand') in ('left','right')
                        and l.get('evidence') and l['evidence'] in str(source) for l in links)
                    or not evidence or evidence not in str(source) or not _PLACEMENT_RELEASE.search(evidence)
                    or not _mentions_entity(evidence,objects[prop]) or not _mentions_entity(evidence,objects[destination])
                    or source_has_coordinates(evidence,command.get('position') or [],source)
                    or re.search(r'\d+(?:\.\d+)?\s*(?:미터|센티미터|m\b|cm\b)',evidence,re.I)):
                continue
            owner=next(iter(owners));hands={l['hand'] for l in links}
            paired=[a for a in beat['actions'] if a is not command and a.get('subject')==owner
                and objects.get(owner,{}).get('kind')=='human' and a.get('action') in ('reach','hold')
                and a.get('target')==prop and a.get('ownership')=='release'
                and a.get('releaseTarget')==destination and a.get('hand') in hands and not a.get('motion')]
            prior_release=any(a.get('ownership') in ('release','transfer') and prop in (a.get('subject'),a.get('target'))
                              for a in previous_actions)
            if len(paired)==1 and not prior_release:
                redundant.add(slot)
                changes.append({'beat':index,'before':deepcopy(command),'after':None,
                    'representedBy':deepcopy(paired[0]),'sourceQuote':evidence,
                    'reason':'paired_release_prop_command_redundant'})
        if redundant:beat['actions']=[a for slot,a in enumerate(beat['actions']) if slot not in redundant]
        for action in beat.get('actions',[]):
            motion=action.get('motion') or {};evidence=motion.get('evidence') or ''
            actor=action.get('subject');position=action.get('position')
            prior=previous_actions[:];previous_actions.append(action)
            receiving=action.get('releaseTarget')
            links=[link for link in result.get('initialOwnership',[]) if isinstance(link,dict) and link.get('prop')==actor]
            if (objects.get(actor,{}).get('kind')=='prop' and action.get('action')=='move'
                    and action.get('ownership')=='release' and receiving==action.get('target')
                    and receiving!=actor and objects.get(receiving,{}).get('kind')=='prop'
                    and len(links)==1 and objects.get(links[0].get('owner'),{}).get('kind')=='human'
                    and links[0].get('hand') in ('left','right')
                    and action.get('hand') in (None,links[0]['hand'])
                    and links[0].get('evidence') and links[0]['evidence'] in str(source)
                    and evidence.strip() and evidence in str(source) and _mentions_entity(evidence,objects[actor])
                    and _PLACEMENT_RELEASE.search(evidence) and motion.get('distance') in (None,0)
                    and not source_has_coordinates(evidence,position,source)):
                owner=links[0]['owner']
                changed_owner=any(a.get('target')==actor and (a.get('ownership') in ('release','transfer')
                    or a.get('ownership')=='keep' and a.get('subject')!=owner) for a in prior)
                moving_owner=any(a is not action and a.get('subject')==owner
                    and action_channel(a.get('action'),a.get('bodyPart')) in ('movement','posture')
                    and (a.get('position')!=origins[owner] or a.get('yaw')!=yaws[owner]) for a in beat.get('actions',[]))
                if not changed_owner and not moving_owner:
                    before=deepcopy(action)
                    action.update(subject=owner,action='hold',target=actor,hand=links[0]['hand'],
                                  position=origins[owner][:],yaw=yaws[owner],motion=None)
                    changes.append({'beat':index,'subject':owner,'before':before,'after':deepcopy(action),
                                    'sourceQuote':evidence,'reason':'owned_prop_release_actor_recovered'})
                    actor=owner;position=action['position'];motion={};evidence=''
            if (action.get('action') in ('walk','run','move') and motion.get('reference')=='target'
                    and motion.get('mode') not in ('follow','alongside') and evidence.strip() and evidence in str(source)
                    and re.search(r'다가|접근|\bapproach',evidence,re.I)):
                amounts=re.findall(r'(\d+(?:\.\d+)?)\s*(?:m\b|미터)',evidence,re.I)
                step=bool(re.search(r'한\s*걸음|\bone\s+step\b',evidence,re.I))
                resolved=float(amounts[0]) if len(amounts)==1 else .6 if step else None
                if motion.get('distance')!=resolved:
                    changes.append({'beat':index,'subject':actor,'reason':'source_bounded_approach_distance',
                        'before':motion.get('distance'),'after':resolved,'sourceQuote':evidence})
                    action['motion']={**motion,'distance':resolved};motion=action['motion']
            if (action.get('action') in ('walk','run','move') and motion.get('reference')=='target'
                    and not action.get('target') and evidence.strip() and evidence in str(source)
                    and not re.search(r'다가가지\s*않|접근하지\s*않|(?:do\s+not|never)\s+(?:approach|move)',evidence,re.I)):
                # Scope identity matching to the destination phrase, excluding
                # the actor and the prop mentioned earlier in the same sentence.
                phrases=re.findall(r'([^\s.!?\n]{1,60}?)(?:에게|한테|쪽으로)\s*(?:다가|접근)',evidence)
                phrases+=re.findall(r'\b(?:towards?|approach(?:es|ing)?)\s+([^.!?\n]+)',evidence,re.I)
                candidates={s['id'] for phrase in phrases for s in objects.values()
                    if s['id']!=actor and _mentions_entity(phrase.rsplit(',',1)[-1],s)}
                if len(candidates)==1:
                    before=deepcopy(action)
                    amount=re.search(r'(\d+(?:\.\d+)?)\s*(?:m\b|미터)',evidence,re.I)
                    action.update(target=next(iter(candidates)),motion={**motion,
                        'distance':float(amount[1]) if amount else None})
                    changes.append({'beat':index,'subject':actor,'before':before,'after':deepcopy(action),
                        'sourceQuote':evidence,'reason':'unique_source_movement_target'})
            target=action.get('target')
            if (action.get('action') in ('walk','run','move')
                    and (not motion or motion.get('reference') == 'target'
                         and motion.get('mode') in (None, 'approach', 'slow') and not evidence)
                    and target in objects and target!=actor and actor in objects and position==origins.get(actor)):
                quotes=[]
                for line in action_lines:
                    if (not _mentions_entity(line,objects[actor])
                            or re.search(r'않|금지|\b(?:not|never)\b',line,re.I)
                            or not re.search(r'걷|걸어|달려|이동|\b(?:walk|run|move)\w*\b',line,re.I)):
                        continue
                    phrases=re.findall(r'([^\s.!?]+?)\s*(?:(?:을|를)\s*향해|쪽으로\s*(?:걸어|걷|달려|이동))',line)
                    phrases+=re.findall(r'\btowards?\s+(?:the\s+)?([^.!?]+)',line,re.I)
                    if any(_mentions_entity(phrase,objects[target]) for phrase in phrases):
                        quotes.append(line)
                if len(quotes)==1 and not source_has_coordinates(quotes[0],position,source):
                    quote=quotes[0]
                    amount=re.findall(r'(?<![\d.])(\d+(?:\.\d+)?)\s*(?:m\b|미터)',quote,re.I)
                    if len(amount)<=1:
                        before=deepcopy(action)
                        distance=float(amount[0]) if amount else .6 if re.search(r'한\s*걸음|\bone\s+step\b',quote,re.I) else None
                        action['motion']={'reference':'target','distance':distance,'evidence':quote,'mode':motion.get('mode') or 'approach'}
                        changes.append({'beat':index,'subject':actor,'before':before,'after':deepcopy(action),
                                        'sourceQuote':quote,'reason':'source_named_target_replaces_noop_walk'})
            if (action.get('action') not in ('walk','run','move') or motion.get('reference')!='absolute'
                    or position!=origins.get(actor) or not motion.get('distance')
                    or not evidence.strip() or evidence not in str(source)
                    or source_has_coordinates(evidence,position,source)):continue
            candidates=[s['id'] for s in objects.values() if s['id']!=actor and _mentions_entity(evidence,s)]
            if len(candidates)!=1:continue
            before=deepcopy(action)
            amount=re.search(r'(\d+(?:\.\d+)?)\s*(?:m\b|미터)',evidence,re.I)
            action.update(target=candidates[0],motion={**motion,'reference':'target',
                'distance':float(amount[1]) if amount else None})
            changes.append({'beat':index,'subject':actor,'before':before,'after':deepcopy(action),
                'sourceQuote':evidence,'reason':'unique_source_destination_replaces_noop'})
        for action in beat.get('actions',[]):
            if action_channel(action.get('action'),action.get('bodyPart')) in ('movement','posture'):
                position = action.get('position')
                if isinstance(position, list):
                    origins[action['subject']] = position[:]
                yaws[action['subject']]=action.get('yaw',yaws.get(action['subject'],0))
    from .scene_intent import source_scene_sections
    sections=source_scene_sections(source)
    initial_text=sections[0]['text'] if sections else str(source)
    kept=[]
    for relation in result.get('relations',[]):
        prop=relation.get('subject');destination=relation.get('target');evidence=relation.get('evidence') or ''
        owners={l.get('owner') for l in result.get('initialOwnership',[]) if l.get('prop')==prop}
        releases=[a for beat in result.get('beats',[])[1:] for a in beat.get('actions',[])
            if a.get('subject') in owners and a.get('target')==prop and a.get('ownership')=='release'
            and a.get('releaseTarget')==destination]
        if (relation.get('kind')=='supported_by' and relation.get('scope')=='initial'
                and len(owners)==1 and releases and evidence and evidence in str(source)
                and evidence not in initial_text and _PLACEMENT_RELEASE.search(evidence)):
            changes.append({'before':deepcopy(relation),'after':None,'sourceQuote':evidence,
                            'reason':'future_support_represented_by_release'})
        else:kept.append(relation)
    if 'relations' in result:result['relations']=kept
    return result,changes


def object_reference_candidates(subjects, value, *, kind=None):
    if not isinstance(value,str):return set()
    from .object_union import gendered_cast_role, lettered_person_alias
    objects={s['id']:s for s in subjects}
    if value in objects:return {value} if kind is None or objects[value].get('kind')==kind else set()
    key=lambda text:' '.join(text.split()).casefold()
    aliases={}
    named_candidates = set()
    named_role = gendered_cast_role(value)
    for ident,subject in objects.items():
        if kind is not None and subject.get('kind')!=kind:continue
        label=subject.get('label','')
        if subject.get('kind') == 'human':
            if named_role and gendered_cast_role(label) == named_role:
                named_candidates.add(ident)
            if letter := lettered_person_alias(label):
                aliases.setdefault(key(letter), set()).add(ident)
        for name in (ident,label,*re.split(r'[_\s/·,():：]+',ident+' '+label)):
            if len(name.strip())>=2:aliases.setdefault(key(name),set()).add(ident)
    matched = aliases.get(key(value), named_candidates)
    if not matched and kind == 'prop' and (category := scene_prop_key(value)):
        # Resolve vocabulary aliases consistently before checking uniqueness.
        return {ident for ident, item in objects.items()
                if item.get('kind') == 'prop' and scene_prop_key(item) == category}
    if matched or kind not in (None, 'human'):
        return matched
    from ..assets.asset_object_bindings import character_gender
    role = character_gender(value)
    if not role:
        return set()
    from .object_union import PERSON_TYPES
    if key(value) not in PERSON_TYPES and key(value) not in ('male', 'female', 'man', 'woman', 'boy', 'girl'):
        return set()
    registered = {ident for ident, row in objects.items() if row.get('kind') == 'human'
                  and re.fullmatch(r'requested_' + role + r'_\d+', ident)}
    return registered if len(registered) == 1 else set()


def normalize_relation_references(design, relations):
    """Resolve only registered IDs or unique exact labels; quarantine uncertainty."""
    objects={s['id']:s for s in design.get('subjects',[])}
    aliases={}
    key=lambda value:' '.join(value.split()).casefold()
    for ident,subject in objects.items():
        for value in (ident,subject.get('label')):
            if isinstance(value,str) and value.strip():aliases.setdefault(key(value),set()).add(ident)
    kept=[];report={'changes':[],'issues':[],'allowedObjectIds':sorted(objects),'aiCalls':0}
    for index,original in enumerate(relations):
        relation=deepcopy(original);candidates={};reason=None;changes=[]
        if not isinstance(relation,dict):reason='malformed_relation'
        else:
            for field in ('subject','target'):
                value=relation.get(field)
                expected=({'subject':'prop','target':'human'} if relation.get('kind')=='held_by' else {}).get(field)
                exact=({ident for ident in aliases.get(key(value),set())
                    if expected is None or objects[ident].get('kind')==expected} if isinstance(value,str) else set())
                matches=(object_reference_candidates(list(objects.values()),value,kind=expected)
                    if isinstance(value,str) and value in objects or not exact else exact)
                candidates[field]=sorted(matches)
                if expected and isinstance(value,str) and value in objects and objects[value].get('kind')!=expected:
                    reason='reference_kind_mismatch'
                if len(matches)!=1:
                    reason=reason or ('ambiguous_reference' if len(matches)>1 else 'unknown_reference')
                else:
                    ident=next(iter(matches));relation[field]=ident
                    if ident!=value:changes.append({'path':f'relations[{index}].{field}',
                        'before':value,'after':ident,'reason':'unique_registered_reference'})
            if reason is None and relation['subject'] == relation['target']:
                if (relation.get('kind') == 'unsupported' and not str(relation.get('evidence') or '').strip()
                        and relation.get('distance') in (None, 0)):
                    report['changes'].append({'path':f'relations[{index}]', 'before':deepcopy(original),
                                              'after':None, 'reason':'empty_self_relation_removed'})
                    continue
                reason = 'self_reference'
        if reason:
            report['issues'].append({'stage':'relation_reference','relationIndex':index,'reason':reason,
                'severity':'core','validationStatus':'unverified','original':deepcopy(original),'candidates':candidates})
        else:
            kept.append(relation);report['changes'].extend(changes)
    return kept,report


_OPPOSITE_SEAT_ENDS = re.compile(r'양\s*(?:쪽\s*)?끝|opposite\s+ends|either\s+end', re.I)
_MEASURED_DISTANCE = re.compile(r'\d+(?:\.\d+)?\s*(?:cm\b|m\b|센티미터|미터|met(?:er|re)s?\b|ft\b|feet\b)', re.I)


def _qualitative_shared_seat(relation, relations, objects, request):
    evidence = relation.get('evidence') or ''
    pair = {relation['subject'], relation['target']}
    if (relation.get('referenceFrame') != 'screen' or not evidence or evidence not in request
            or _MEASURED_DISTANCE.search(evidence)
            or any(objects.get(ident, {}).get('kind') != 'human' for ident in pair)):
        return None
    links = [row for row in relations if row.get('kind') == 'supported_by' and row['subject'] in pair]
    targets = {row['target'] for row in links}
    if len(targets) != 1 or {row['subject'] for row in links} != pair:
        return None
    support = next(iter(targets))
    if scene_prop_key(objects.get(support, {}).get('label')) not in ('sofa', 'bench', 'subway_seat'):
        return None
    quotes = [quote for row in links if (quote := row.get('evidence')) and quote in request]
    if any(_MEASURED_DISTANCE.search(quote) for quote in quotes):
        return None
    return support if any(_OPPOSITE_SEAT_ENDS.search(quote) for quote in quotes) else None


def prioritize_relations(design, relations, request):
    """Only source-supported directional constraints may relocate authored staging."""
    from ..resources.scene_props import scene_environment_type
    from .scene_intent import source_scene_sections

    walls = {subject['id'] for subject in design.get('subjects', [])
             if subject.get('kind') == 'prop' and scene_environment_type(subject.get('label')) == 'wall'}
    directions={'left_of':r'왼|좌측|left','right_of':r'오른|우측|right',
        'behind':r'뒤|후방|behind','in_front_of':r'앞|전방|in front'}
    opposites={'left_of':'right_of','right_of':'left_of','behind':'in_front_of','in_front_of':'behind'}
    sections=source_scene_sections(request)
    opening=''
    if len(sections)>1:
        prefix=request.split(sections[0]['heading'],1)[0]
        opening=re.split(r'(?<![\d.])0\s*(?:초)?\s*[~～–—-]',prefix,maxsplit=1)[0]+sections[0]['text']
    kept=[];rows=[];suppressed=[];distances=[]
    scope_changes=[]
    for relation in deepcopy(relations):
        evidence=relation.get('evidence') or ''
        quoted=bool(evidence and evidence in request)
        kind=relation.get('kind');pattern=directions.get(kind)
        opposite=opposites.get(kind)
        # A phrase naming the rear wall describes the wall, so a foreground
        # object's relation to that wall is the inverse.
        wall_is_subject = relation.get('subject') in walls
        wall_is_target = relation.get('target') in walls
        wall_evidence = (quoted and kind in ('behind', 'in_front_of')
                         and wall_is_subject != wall_is_target and REAR_WALL_SOURCE.search(evidence))
        if wall_evidence:
            kind = 'behind' if wall_is_subject else 'in_front_of'
            relation['kind'] = kind
            pattern = directions[kind]
        elif quoted and pattern and not re.search(pattern,evidence,re.I) and re.search(directions[opposite],evidence,re.I):
            relation['kind']=kind=opposite;pattern=directions[kind]
        explicit=bool(wall_evidence or (quoted and (pattern is None or re.search(pattern,evidence,re.I))))
        if (explicit and pattern and relation.get('scope')=='entire' and evidence in opening
                and not re.search(r'끝까지|계속|전\s*구간|내내|throughout|always|remain',evidence,re.I)):
            for track in design.get('tracks',[]):
                motion=track.get('motion') or {}
                route_quote=motion.get('evidence') or ''
                if (track.get('subject')!=relation['subject'] or track.get('action') not in ('walk','run','move')
                        or motion.get('reference')!='target' or not route_quote or route_quote not in request
                        or route_quote in opening):
                    continue
                approach_to_anchor = (track.get('target') == relation['target']
                    and motion.get('mode') in ('approach', 'slow', None)
                    and re.search(r'가까이|다가|접근|\bapproach\w*\b|\bcloser\b', route_quote, re.I))
                if approach_to_anchor or any(row.get('subject')==track.get('target') and row.get('target')==relation['target']
                       and row.get('kind')==opposite and row.get('referenceFrame','world')=='world'
                       and row.get('evidence') and row['evidence'] in request
                       and re.search(directions[opposite],row['evidence'],re.I) for row in relations):
                    relation['scope']='initial'
                    scope_changes.append({'subject':relation['subject'],'target':relation['target'],
                        'sourceQuote':evidence,'destinationQuote':route_quote,'reason':'opening_relation_ends_at_source_move'})
                    break
        entry={'relation':deepcopy(relation),'priority':'explicit' if explicit else 'inferred',
               'sourceMatched':quoted}
        rows.append(entry)
        if pattern and not explicit:
            suppressed.append({**entry,'reason':'inferred_direction_cannot_relocate_authored_positions'})
        else:kept.append(relation)
        match=re.search(r'(\d+(?:\.\d+)?)\s*(?:m\b|미터)',evidence,re.I) if quoted else None
        if match and pattern and relation.get('subject')!=relation.get('target'):
            distance=float(match[1])
            if 0<distance<=50:
                distances.append({'subject':relation['subject'],'target':relation['target'],
                    'kind':'distance','scope':'initial','referenceFrame':'world','distance':distance,'evidence':evidence})
    # Opposite ends of a seat describe blocking. A model-estimated screen
    # distance must not override that geometry as an exact world-space length.
    objects={obj['id']:obj for obj in design.get('subjects', [])}
    seat_spacing=[]
    for relation in kept:
        if relation.get('kind')!='distance' or not isinstance(relation.get('distance'),(int,float)):
            continue
        support = _qualitative_shared_seat(relation, kept, objects, request)
        if support:
            seat_spacing.append({**relation, 'support':support, 'reason':'qualitative_shared_seat_spacing'})
        elif (evidence := relation.get('evidence')) and evidence in request and _MEASURED_DISTANCE.search(evidence):
            distances.append(relation)
        else:
            suppressed.append({'relation': deepcopy(relation), 'reason': 'exact_distance_missing_source_measure'})
    kept=[r for r in kept if r.get('kind')!='distance']
    return kept,{'status':'classified','relations':rows,'suppressed':suppressed,'distances':distances,
                'seatSpacing':seat_spacing,'scopeChanges':scope_changes}


def source_support_placements(direction, source):
    """Recognize literal support clauses without promoting later placement to opening state."""
    from ..resources.scene_props import scene_support_is_planar
    from ..scenario.sections import mask_dialogue
    from .scene_intent import source_scene_sections

    props = [row for row in direction['subjects'] if row['kind'] == 'prop']
    terms = {}
    for row in props:
        key = scene_prop_key(row)
        names = [re.escape(label) for label in dict.fromkeys([row['label'], *(CATALOG[key][0] if key else ())])]
        if key == 'cup':
            names.append(r'(?:커피|차|음료)\s+(?:한|두|세|\d+)\s*잔')
        terms[row['id']] = '(?:' + '|'.join(names) + ')'
    placements = []
    for card, section in enumerate(source_scene_sections(source) or [{'text': source}]):
        for quote in re.split(r'[.!?。\n]', mask_dialogue(section['text'])):
            if not re.search(r'놓(?:여|인|여진)|얹(?:힌|혀)|올려(?:진|져)|placed|resting', quote, re.I):
                continue
            if re.search(r'않|금지|\b(?:not|never)\b', quote, re.I):
                continue
            # Accept a unique pair with either a locative support or a modifying
            # placement phrase, independent of object names and catalog classes.
            matches = []
            for child in props:
                for parent in props:
                    if child is parent or not scene_support_is_planar(parent):
                        continue
                    item, surface = terms[child['id']], terms[parent['id']]
                    located = re.search(
                        surface + r'(?:\s*(?:위|상판|표면))?\s*(?:에는|에|위에)[^,]{0,28}?'
                        + item + r'(?:들)?(?:이|가|은|는)?\s*(?:놓(?:여|인)|얹혀|올려져)', quote, re.I)
                    modified = re.search(
                        item + r'(?:들)?(?:이|가|은|는)\s+놓(?:인|여진)\s+' + surface, quote, re.I)
                    placed_on = re.search(
                        item + r'(?:들)?(?:이|가|은|는)\s+' + surface
                        + r'\s*(?:위|상판|표면)?\s*(?:에|에는)\s*(?:놓여|놓인|얹혀|올려져)', quote, re.I)
                    if located or modified or placed_on:
                        matches.append((child['id'], parent['id']))
            if len(matches) == 1:
                child, parent = matches[0]
                row = {'subject': child, 'target': parent, 'kind': 'supported_by', 'scope': 'initial',
                       'referenceFrame': 'world', 'evidence': quote.strip()}
                key = (child, parent)
                if not any((found['subject'], found['target']) == key and found_card <= card
                           for found_card, found in placements):
                    placements.append((card, row))
    return placements


def _open_container_bounds(subject):
    """Find the bottom and interior wall faces of an open physical proxy."""
    from ..resources.scene_props import scene_local_prop_parts
    parts = [(center, extent) for shape, center, extent, _ in scene_local_prop_parts(subject)
             if shape == 'box']
    bottoms = [(c, s) for c, s in parts if min(s[:2]) >= .5 and s[2] < .4
               and abs(c[0]) < .12 and abs(c[1]) < .12]
    if not bottoms:
        return None
    center, size = min(bottoms, key=lambda part: part[0][2])
    top = center[2] + size[2]/2
    if any(c[2]-s[2]/2 > top and min(s[:2]) >= .5 for c,s in parts):
        return None
    low, high = [center[i]-size[i]/2 for i in range(3)], [center[i]+size[i]/2 for i in range(3)]
    for i in (0, 1):
        sides = [[c[i]-sign*s[i]/2 for c,s in parts if sign*c[i] > .25 and s[i] < .22
                  and s[1-i] > .45 and c[2]+s[2]/2 > top+.1] for sign in (-1, 1)]
        if not all(sides):
            return None
        low[i], high[i] = max(low[i], max(sides[0])), min(high[i], min(sides[1]))
    return (low, high) if all(low[i] < high[i] for i in (0, 1)) else None


def resolve_opening_pickup_placements(plan, source):
    """Place a stationary, source-supported pickup within the authored actor's reach."""
    from math import dist
    from ..resources.scene_motion import _scene_rotate_xy, human_pose, sample_track
    from ..resources.scene_props import scene_local_prop_parts, scene_part_bounds, scene_support_is_planar
    from .scene_state import _support_contains, _supported_prop_xy, support_top

    objects = {row['id']: row for row in plan['subjects']}
    relations = (plan.get('spatialContext') or {}).get('relations', ())
    declared = [(row['subject'], row['target'], row['evidence'], 'supported_by')
                for card, row in source_support_placements(plan, source) if card == 0]
    declared.extend((row['subject'], row['target'], None, row['kind']) for row in relations
                    if row.get('kind') in ('supported_by', 'inside') and row.get('scope') == 'initial')
    supports = {}
    for item, surface, quote, kind in declared:
        supports.setdefault(item, {}).setdefault(surface, {}).setdefault(kind, quote)
    changes = []
    for item, parents in supports.items():
        if len(parents) != 1:
            continue
        surface, descriptions = next(iter(parents.items()))
        prop, support = objects.get(item), objects.get(surface)
        inside = 'inside' in descriptions
        evidence = descriptions['inside' if inside else 'supported_by']
        if (not prop or not support or support['kind'] != 'prop' or prop['kind'] != 'prop'
                or prop.get('geometryLocked') or (not inside and not scene_support_is_planar(support))
                or source_has_coordinates(source, prop['position'], source)
                or any(row['prop'] == item for row in plan.get('initialOwnership', ()))
                or any(row['subject'] == item for row in (plan.get('executionLinks') or {}).get('attachments', ()))):
            continue
        bounds = _open_container_bounds(support) if inside else None
        if inside and not bounds:
            continue
        pickup = min((row for row in plan['tracks'] if row.get('target') == item and row['action'] == 'hold'
                      and row.get('ownership') not in ('release', 'transfer')), key=lambda row: row['start'], default=None)
        if not pickup or pickup.get('handPosition') or pickup.get('pickupSupport') not in (None, surface):
            continue
        time = (pickup['start'] + pickup['end']) / 2
        if any(row['subject'] in (item, surface) and row['start'] <= time for row in plan['tracks']):
            continue
        actor = sample_track(plan, pickup['subject'], time)
        pose = human_pose(actor)
        hand = (pickup.get('hand') or 'right')[0].upper()
        scale = objects[pickup['subject']]['size']
        local = _scene_rotate_xy([a*b for a,b in zip(pose['joints'][hand + '_Shoulder'],scale)], actor['yaw'])
        shoulder = [a + b for a, b in zip(actor['position'], local)]
        low, high = scene_part_bounds(scene_local_prop_parts(prop))
        center = _scene_rotate_xy([(a+b)*s/2 for a,b,s in zip(low,high,prop['size'])], prop['yaw'])
        top = support['position'][2] + bounds[1][2] * support['size'][2] if bounds else support_top(support)
        base_z = top - low[2] * prop['size'][2]
        local_corners = [_scene_rotate_xy([x*prop['size'][0], y*prop['size'][1], 0], prop['yaw'])
                         for x in (low[0], high[0]) for y in (low[1], high[1])]
        current = prop['position']
        current_distance = dist(shoulder, [a+b for a,b in zip(current,center)])
        on_surface = abs(current[2] - base_z) <= .025 and all(
            _support_contains(support, [current[0]+x, current[1]+y], bounds=bounds) for x,y,_ in local_corners)
        positioned = any(row.get('subject') == item and row.get('kind') in (*_RELATIONS, 'adjacent', 'near', 'distance')
                         and row.get('scope') in ('initial', 'entire') for row in relations)
        if on_surface and (current_distance <= .56*scale[2] or positioned):
            pickup.setdefault('pickupSupport', surface)
            continue
        if positioned:
            continue
        desired = [shoulder[i] - center[i] for i in range(2)]
        trials = []
        for shift in (0, -.14, .14, -.28, .28, -.42, .42):
            nudge = _scene_rotate_xy([0, shift, 0], support['yaw'])
            point = [desired[i] + nudge[i] for i in range(2)]
            point = _supported_prop_xy(support, {**prop, 'position': [*point, base_z]}, bounds=bounds)
            corners = [[point[0] + x, point[1] + y] for x, y, _ in local_corners]
            if not all(_support_contains(support, corner, bounds=bounds) for corner in corners):
                continue
            box = [(min(c[i] for c in corners), max(c[i] for c in corners)) for i in range(2)]
            occupied = False
            for other in objects.values():
                if other['kind'] != 'prop' or other['id'] in (item, surface):
                    continue
                position = other['position']
                if not position[2] < base_z + prop['size'][2] or position[2] + other['size'][2] <= base_z:
                    continue
                delta = _scene_rotate_xy([1., 0., 0.], other['yaw'])
                radii = [(abs(delta[i])*other['size'][0] + abs(delta[1-i])*other['size'][1])/2 for i in range(2)]
                if all(box[i][0] < position[i] + radii[i] and box[i][1] > position[i] - radii[i] for i in range(2)):
                    occupied = True
                    break
            if not occupied:
                position = [*point, base_z]
                goal = [a+b for a,b in zip(position,center)]
                trials.append((dist(shoulder, goal),position))
        if trials:
            distance, position = min(trials)
            pickup['pickupSupport'] = surface
            if on_surface and distance >= current_distance - .001:
                continue
            before = prop['position']
            prop['position'] = position
            changes.append({'subject': item, 'support': surface, 'before': before, 'after': position,
                            'shoulderToGripMetres': round(distance, 4), 'eventIds': pickup.get('eventIds', []),
                            'relation': 'inside' if inside else 'supported_by', 'evidence': evidence})
    return changes


def apply_scene_support_placements(plan, source):
    """Attach a stated prop to its support from the authored scene cut onward."""
    from math import cos, radians, sin
    from ..resources.scene_motion import _scene_rotate_xy, sample_track
    from ..resources.scene_props import scene_support_bounds
    from .scene_contract import SceneValidationError, validate_scene

    subjects = {row['id']: row for row in plan['subjects']}
    attachments = list((plan.get('executionLinks') or {}).get('attachments', ()))
    duration = plan['scenes'][-1]['end']
    opening = {}
    for shot in plan['scenes']:
        opening.setdefault(shot.get('sourceCard'), shot)
    declared = source_support_placements(plan, source)
    changes = []
    for card, relation in declared:
        if card == 0 or card not in opening:
            continue
        child, parent = (subjects[relation[key]] for key in ('subject', 'target'))
        subject, target = child['id'], parent['id']
        shot = opening[card]
        start = shot['start']
        change = {'subject': subject, 'target': target, 'sourceCard': card,
                  'evidence': relation['evidence'], 'start': start}
        if (shot['camera'].get('transition') != 'cut'
                and (shot.get('continuity') or {}).get('mode') not in ('time_jump', 'location_change')):
            continue
        parents = {row['target'] for scene_card, row in declared
                   if scene_card == card and row['subject'] == subject}
        if len(parents) > 1:
            changes.append({**change, 'status': 'conflict', 'reason': 'ambiguous_scene_support'})
            continue
        bound = next((link for link in attachments if link['subject'] == subject and link['start'] <= start < link['end']), None)
        if bound:
            if bound['parent'] != target:
                changes.append({**change, 'status': 'conflict', 'reason': 'overlapping_support_state'})
            continue
        # A cut cannot overwrite a known hold or a continuously authored move.
        tracks = [track for track in plan['tracks']
                  if track['subject'] == subject or track.get('target') == subject
                  and track['action'] == 'hold']
        last_hold = max((track for track in tracks if track['start'] < start and track['action'] == 'hold'),
                        key=lambda track: track['start'], default=None)
        initially_held = any(link['prop'] == subject for link in plan.get('initialOwnership', ()))
        if (any(track['start'] < start < track['end'] for track in tracks)
                or last_hold and last_hold.get('ownership') != 'release'
                or initially_held and not last_hold):
            changes.append({**change, 'status': 'conflict', 'reason': 'active_object_state'})
            continue
        end = min([duration,
                   *(track['start'] for track in tracks if track['start'] >= start),
                   *(opening[later]['start'] for later, row in declared
                     if later > card and later in opening and row['subject'] == subject and row['target'] != target
                     and (opening[later]['camera'].get('transition') == 'cut'
                          or (opening[later].get('continuity') or {}).get('mode') in ('time_jump', 'location_change'))),
                   *(link['start'] for link in attachments if link['subject'] == subject and link['start'] > start)])
        if end <= start:
            continue
        parent_state = sample_track(plan, target, start)
        child_state = sample_track(plan, subject, start)
        low, high = scene_support_bounds(parent)
        size = parent['size']
        relative_yaw = child_state['yaw'] - parent_state['yaw']
        angle = radians(relative_yaw)
        half = [(abs(cos(angle)) * child['size'][axis] + abs(sin(angle)) * child['size'][1-axis]) / 2
                for axis in (0, 1)]
        limits = [(low[i]*size[i]+half[i], high[i]*size[i]-half[i]) for i in (0, 1)]
        top = high[2] * size[2]
        if any(lower > upper for lower, upper in limits):
            changes.append({**change, 'status': 'conflict', 'reason': 'support_footprint_too_small'})
            continue
        occupied = []
        for other in plan['subjects']:
            if other['id'] in (subject, target) or other['kind'] != 'prop':
                continue
            state = sample_track(plan, other['id'], start)
            delta = [a-b for a,b in zip(state['position'], parent_state['position'])]
            if -other['size'][2] < delta[2]-top < child['size'][2]:
                position = _scene_rotate_xy(delta, -parent_state['yaw'])
                turn = radians(state['yaw'] - parent_state['yaw'])
                clearance = [(abs(cos(turn))*other['size'][axis] + abs(sin(turn))*other['size'][1-axis])/2
                             for axis in (0, 1)]
                occupied.append((position, clearance))
        axes = [[(lo+hi)/2, lo, hi, (3*lo+hi)/4, (lo+3*hi)/4] for lo, hi in limits]
        candidates = ((x, y) for x in axes[0] for y in axes[1])
        point = next((point for point in candidates
                      if all(any(abs(point[i]-pos[i]) >= half[i]+extent[i]+.015 for i in (0, 1))
                             for pos, extent in occupied)), None)
        if point is None:
            changes.append({**change, 'status': 'conflict', 'reason': 'support_footprint_occupied'})
            continue
        link = {'subject': subject, 'parent': target, 'offset': [*point, top],
                'yawOffset': relative_yaw, 'start': start, 'end': end}
        revised_links = {'contacts': [], 'requirements': [], **(plan.get('executionLinks') or {}),
                         'attachments': [*attachments, link]}
        try:
            plan = validate_scene({**plan, 'executionLinks': revised_links}, duration)
        except SceneValidationError as error:
            changes.append({**change, 'status': 'conflict', 'reason': 'invalid_attachment', 'details': error.issues})
            continue
        attachments.append(link)
        changes.append({**change, 'status': 'placed', 'end': end, 'offset': link['offset']})
    return plan, changes


def normalize_initial_ownership(design, request=''):
    """Repair only explicit registered references and source-backed initial roles."""
    result=deepcopy(design);changes=[]
    rows=result.get('initialOwnership')
    if not isinstance(rows,list):return result,changes
    subjects=[s for s in result.get('subjects',[]) if isinstance(s,dict)]
    objects={s.get('id'):s for s in subjects if isinstance(s.get('id'),str)}
    from .scene_intent import source_scene_sections
    from .scene_execution_links import _mentions_entity
    sections=source_scene_sections(request)
    initial=sections[0]['text'] if sections else str(request or '')
    def resolve(value,kind):
        if isinstance(value,dict) and set(value)=={'id'}:value=value['id']
        if not isinstance(value,str):return value
        if value in objects:return value
        matches=[s['id'] for s in subjects if s.get('kind')==kind and any(isinstance(s.get(k),str)
            and s[k].strip().casefold()==value.strip().casefold() for k in ('id','label'))]
        return matches[0] if len(matches)==1 else value
    def terms(subject):
        from ..resources.scene_props import scene_prop_key
        key=scene_prop_key(subject.get('label'))
        return [t for t in [subject.get('id'),subject.get('label'),*(CATALOG[key][0] if key else ())] if t]
    def quote(prop,owner,holding=False,unique=False):
        matches=[]
        for line in re.split(r'[\n.!?]',initial):
            if not _mentions_entity(line,prop) or not _mentions_entity(line,owner):continue
            if re.search(r'않|금지|아닌|(?:안|못)\s*(?:들고|쥐고|잡고)|\b(?:not|never|without)\b',line,re.I):continue
            if holding:
                hold=re.search(r'들고|쥐고|잡고|\bhold(?:s|ing)?\b|\bcarrying\b',line,re.I)
                if hold:
                    prefix=line[:hold.start()]
                    actors=re.findall(r'([^\s,]+?)(?:은|는|이|가)\s',prefix)
                    people=[s for s in subjects if s.get('kind')=='human']
                    named=[a for a in actors if any(_mentions_entity(a,s) for s in people)]
                    owners=[s['id'] for s in people if named and _mentions_entity(named[-1],s)]
                    if (owners==[owner['id']] or not named and any(
                            re.search(re.escape(t)+r'\s+(?:is\s+)?$',prefix,re.I) for t in terms(owner))):matches.append(line.strip())
            else:
                a='(?:'+'|'.join(map(re.escape,terms(owner)))+')'
                b='(?:'+'|'.join(map(re.escape,terms(prop)))+')'
                placed_on = (a+r'\s*에(?:는|도)?\s*(?:(?!에(?:는|도)\s)[^\n,.!?]){0,60}'
                             +b+r'[^\n,.!?]{0,30}(?:놓여|놓인|올려져|얹혀)')
                if (re.search(a+r'\s*(?:의\s*)?(?:위|상단|표면)(?:에|에서)?[^\n.!?]{0,80}'+b,line,re.I)
                        or re.search(b+r'[^\n.!?]{0,80}(?:\bon\s+(?:the\s+)?'+a+'|'+a+r'\s*(?:의\s*)?(?:위|상단|표면))',line,re.I)
                        or re.search(placed_on,line,re.I)):
                    matches.append(line.strip())
        matches=list(dict.fromkeys(matches))
        return matches[0] if matches and (not unique or len(matches)==1) else None
    reserved_hands = {(resolve(row.get('owner'), 'human'), row['hand']) for row in rows
                      if isinstance(row, dict) and isinstance(row.get('owner'), str)
                      and row.get('hand') in ('left', 'right')}
    kept=[]
    for index,original in enumerate(rows):
        if not isinstance(original,dict):kept.append(original);continue
        link=deepcopy(original)
        for key,kind in (('prop','prop'),('owner','human')):link[key]=resolve(link.get(key),kind)
        prop,owner=objects.get(link.get('prop')) if isinstance(link.get('prop'),str) else None,objects.get(link.get('owner')) if isinstance(link.get('owner'),str) else None
        reason='registered_ownership_reference'
        if prop and owner and prop['kind']=='human' and owner['kind']=='prop' and quote(owner,prop,True):
            link['prop'],link['owner']=link['owner'],link['prop'];prop,owner=owner,prop
            reason='source_backed_ownership_roles'
        if prop and owner and prop['id']!=owner['id'] and prop['kind']==owner['kind']=='prop':
            evidence=quote(prop,owner)
            if evidence:
                relation={'subject':prop['id'],'target':owner['id'],'kind':'supported_by','scope':'initial','referenceFrame':'world'}
                if 'beats' in result:
                    relation['evidence']=evidence
                    target=result.setdefault('relations',[])
                else:
                    context=result.setdefault('spatialContext',{})
                    target=context.setdefault('relations',[]) if isinstance(context,dict) else None
                if isinstance(target,list):
                    existing = next((row for row in target if isinstance(row,dict) and all(
                        row.get(key) == relation[key] for key in ('subject','target','kind','scope'))), None)
                    if existing is None:
                        target.append(relation)
                    else:
                        relation = existing
                    changes.append({'path':f'initialOwnership[{index}]','before':original,'after':relation,
                        'reason':'ownership_to_initial_support'})
                    continue
        if prop and owner and prop['kind']=='prop' and owner['kind']=='human' and link.get('hand') not in ('left','right'):
            evidence=quote(prop,owner,True)
            hands=set(re.findall(r'왼손|오른손|left hand|right hand',evidence or '',re.I))
            values={('left' if h.casefold() in ('왼손','left hand') else 'right') for h in hands}
            if len(values)==1:
                link['hand']=values.pop();link['evidence']=evidence;reason='explicit_initial_ownership_hand'
        if (prop and owner and prop['kind']=='prop' and owner['kind']=='human'
                and not (isinstance(link.get('evidence'),str) and link['evidence'] and link['evidence'] in request)):
            evidence=quote(prop,owner,True,unique=True)
            competing=any(other is not original and isinstance(other,dict) and other.get('owner')==link['owner']
                and other.get('prop')!=link['prop'] and other.get('prop') in objects
                and evidence and _mentions_entity(evidence,objects[other['prop']]) for other in rows)
            if evidence and not competing:
                link['evidence']=evidence;reason='unique_source_ownership_evidence'
        if ('beats' in result and initial and prop and owner and prop['kind'] == 'prop'
                and owner['kind'] == 'human' and not link.get('evidence') and not quote(prop, owner, True)):
            changes.append({'path': f'initialOwnership[{index}]', 'before': original, 'after': None,
                            'reason': 'unsupported_initial_ownership'})
            continue
        evidence = link.get('evidence')
        if (prop and owner and prop['kind'] == 'prop' and owner['kind'] == 'human'
                and link.get('hand') == 'both' and isinstance(evidence, str) and evidence
                and evidence in initial and _mentions_entity(evidence, prop)
                and re.search(r'두\s*손|양손|\bboth hands\b|\btwo hands\b', evidence, re.I)):
            available = next((hand for hand in ('right', 'left')
                              if (owner['id'], hand) not in reserved_hands), None)
            if available is not None:
                link['hand'] = available
                reserved_hands.add((owner['id'], available))
                reason = 'two_hand_grip_represented_by_one_hand'
            else:
                changes.append({'path': f'initialOwnership[{index}]', 'before': original,
                                'after': None, 'reason': 'two_hand_grip_no_available_hand'})
                continue
        if link!=original:changes.append({'path':f'initialOwnership[{index}]','before':original,'after':deepcopy(link),'reason':reason})
        kept.append(link)
    result['initialOwnership']=kept
    if isinstance(result.get('relations'),list):
        relations=[]
        for index,relation in enumerate(result['relations']):
            redundant=(isinstance(relation,dict) and relation.get('kind')=='initialOwnership'
                and relation.get('scope')=='initial' and relation.get('evidence') and relation['evidence'] in request
                and isinstance(relation.get('subject'),str) and isinstance(relation.get('target'),str)
                and any({relation.get('subject'),relation.get('target')}=={link.get('owner'),link.get('prop')}
                    and link.get('evidence') and link['evidence'] in request for link in kept if isinstance(link,dict)))
            if redundant:
                changes.append({'path':f'relations[{index}]','before':deepcopy(relation),
                    'after':None,'reason':'redundant_initial_ownership_relation'})
            else:relations.append(relation)
        result['relations']=relations
    return result,changes


def prepare_initial_ownership(design,relations,request):
    result=deepcopy(design);objects={s['id']:s for s in result['subjects']}
    links=[];remaining=[];changes=[];warnings=[]
    for link in result.get('initialOwnership',[]):
        evidence=link.get('evidence') or ''
        if (link.get('prop') in objects and objects[link['prop']]['kind']=='prop'
                and link.get('owner') in objects and objects[link['owner']]['kind']=='human'
                and evidence and evidence in request):links.append(deepcopy(link))
        else:warnings.append({'stage':'initial_ownership','reason':'unconfirmed_ownership_evidence','link':deepcopy(link)})
    for r in deepcopy(relations):
        prop=objects.get(r.get('subject'),{});owner=objects.get(r.get('target'),{});e=r.get('evidence') or ''
        releases=[t for t in result['tracks'] if t.get('target')==prop.get('id')
                  and t.get('ownership')=='release' and any(l['prop']==prop.get('id') and l['owner']==t['subject'] for l in links)]
        if (r.get('kind')=='supported_by' and owner.get('kind')=='prop' and releases
                and e and e in request and _PLACEMENT_RELEASE.search(e)):
            supports={v['target'] for v in relations if v.get('subject')==prop['id'] and v.get('kind')=='supported_by'}
            if len(supports)==1:
                for t in releases:t['releaseTarget']=owner['id']
                changes.append({'prop':prop['id'],'target':owner['id'],'reason':'release_support_is_destination_not_initial_state'})
                continue
        holding=bool(e and e in request and re.search(r'들고|쥐고|잡고|\bhold(?:s|ing)?\b|\bcarrying\b',e,re.I))
        hand=('left' if re.search(r'왼손|left hand',e,re.I) else 'right' if re.search(r'오른손|right hand',e,re.I) else None)
        if r.get('kind')=='supported_by' and prop.get('kind')=='prop' and owner.get('kind')=='human' and holding and hand:
            link={'prop':prop['id'],'owner':owner['id'],'hand':hand,'evidence':e}
            if not any(l['prop']==link['prop'] for l in links):links.append(link)
            changes.append({'before':r,'after':link,'reason':'initial_hand_ownership_not_support_plane'})
        else:remaining.append(r)
    # A source-confirmed hand owner drives the prop through grip execution.
    # Neither end of that pair may simultaneously drive the other's root.
    owned={frozenset((link['owner'],link['prop'])) for link in links}
    owner_supports={(r.get('subject'),r.get('target')) for r in remaining if r.get('kind')=='supported_by'}
    release_targets={t.get('target') for t in result['tracks'] if t.get('ownership') in ('release','transfer')}
    retained=[]
    for relation in remaining:
        evidence=relation.get('evidence') or ''
        held=next((link for link in links if link['prop']==relation.get('subject')
                   and (link['owner'],relation.get('target')) in owner_supports
                   and link['evidence'] in evidence),None)
        if (relation.get('kind')=='supported_by' and held and relation.get('scope')=='entire'
                and evidence in request and not _PLACEMENT_RELEASE.search(evidence)
                and held['prop'] not in release_targets
                and not re.search(r'위에\s*(?:있|올려|둔|놓)|닿|기대|지탱|\b(?:resting|supported|against)\b', evidence,re.I)):
            changes.append({'before':deepcopy(relation),'after':None,
                            'reason':'held_prop_inherits_owner_location_without_surface_support'})
        elif (relation.get('kind') in ('attached_to','moves_with') and
                frozenset((relation.get('subject'),relation.get('target'))) in owned):
            changes.append({'before':deepcopy(relation),'after':None,
                            'reason':'hand_ownership_supersedes_root_attachment'})
        else:retained.append(relation)
    remaining=retained
    execution_links=result.get('executionLinks')
    if isinstance(execution_links,dict):
        retained=[]
        for attachment in execution_links.get('attachments',[]):
            if frozenset((attachment.get('subject'),attachment.get('parent'))) in owned:
                changes.append({'before':deepcopy(attachment),'after':None,
                                'reason':'hand_ownership_supersedes_cached_attachment'})
            else:retained.append(attachment)
        execution_links['attachments']=retained
    if links or 'initialOwnership' in result:result['initialOwnership']=links
    return result,remaining,{'changes':changes,'warnings':warnings}


def _reanchor_inherited_roots(result, origins):
    """Inherited stationary poses follow placement; explicit destinations stay absolute."""
    changes=[]
    for actor in result['subjects']:
        before=origins[actor['id']]
        if actor['position']==before:continue
        for track in result['tracks']:
            if (track['subject']==actor['id'] and track['action'] in ('idle','dance','turn','crouch')
                    and not track.get('motion') and track.get('position')==before):
                track['position']=actor['position'][:]
                changes.append({'subject':actor['id'],'start':track['start'],'field':'track.position',
                    'before':before[:],'after':track['position'][:],'reason':'inherited_root_follows_initial_placement'})
    return changes


def _place_shared_seat_pair(result, objects, relation, supports, limits):
    """Assign coincident seated actors to distinct positions along the seat."""
    pair={relation['subject'],relation['target']}
    seat=objects[relation['support']]
    actors=[obj for ident,obj in objects.items() if ident in pair]
    initial_sits={track['subject']:track for track in result['tracks'] if track['subject'] in pair
                  and track['start']==0 and track['action']=='sit' and track.get('initialPosture')
                  and track.get('target') in (None,seat['id'])}
    if ({row['subject'] for row in supports if row['target']==seat['id']}!=pair
            or any(track['subject']==seat['id'] and track['position']!=seat['position'] for track in result['tracks'])
            or any((actor.get('initialState') or {}).get('posture')!='sitting' and actor['id'] not in initial_sits
                   for actor in actors)):
        return []
    first, second=actors
    if math.dist(first['position'][:2],second['position'][:2])>1e-6:
        return []
    low,high=scene_support_bounds(seat)
    # Keep each root inside the cushion rather than at the outer edge.
    left=low[0]*seat['size'][0]+.25*first['size'][0]
    right=high[0]*seat['size'][0]-.25*second['size'][0]
    if left>=right:
        return []
    depth=(low[1]+high[1])*.5*seat['size'][1]
    placements=[]
    for actor,seat_x in zip(actors,(left,right)):
        offset=_scene_rotate_xy([seat_x,depth,0],seat['yaw'])
        before=actor['position'][:]
        after=[seat['position'][i]+offset[i] for i in range(2)]+[before[2]]
        policy=limits.get(actor['id'],{})
        maximum=policy.get('maxTranslation')
        if policy.get('locked') or (maximum is not None and math.dist(before,after)>maximum):
            return []
        placements.append((actor,before,after))
    changes=[]
    for actor,before,after in placements:
        actor['position']=after
        track=initial_sits.get(actor['id'])
        if track and track['position'][:2]==before[:2]:
            previous=track['position'][:]
            track['position']=[*after[:2],previous[2]]
            changes.append({'subject':actor['id'],'start':track['start'],'field':'track.position',
                            'before':previous,'after':track['position'][:],'reason':'initial_sit_follows_seat_placement'})
        changes.append({'subject':actor['id'],'target':seat['id'],'field':'position','before':before,'after':after[:],
                        'reason':'overlapping_roots_to_seat_ends'})
    return changes


def apply_initial_distances(design,distances,limits=None,*,seat_spacing=(),supports=()):
    result=deepcopy(design);objects={s['id']:s for s in result['subjects']};changes=[]
    for relation in seat_spacing:
        changes.extend(_place_shared_seat_pair(result,objects,relation,supports,limits or {}))
    for r in distances:
        a,b=objects.get(r['subject']),objects.get(r['target'])
        if not a or not b:continue
        dx,dy=a['position'][0]-b['position'][0],a['position'][1]-b['position'][1]
        current=math.hypot(dx,dy);desired=r['distance']
        if abs(current-desired)<1e-4:continue
        if current<1e-6:raise RelationError('거리 보정의 방향이 불명확합니다.')
        delta=[dx*(desired/current-1),dy*(desired/current-1)]
        policy=(limits or {}).get(a['id'],{})
        if policy.get('locked'):raise RelationError('명시된 거리와 고정 위치가 충돌합니다.')
        if policy.get('maxTranslation') is not None and math.hypot(*delta)>policy['maxTranslation']:
            raise RelationError('거리 보정이 허용 이동 범위를 초과합니다.')
        before=a['position'][:];a['position'][:2]=[v+d for v,d in zip(a['position'][:2],delta)]
        changes.append({'subject':a['id'],'target':b['id'],'before':before,'after':a['position'][:],
                        'reason':'explicit_initial_distance'})
    changes.extend(_reanchor_inherited_roots(result,{s['id']:s['position'][:] for s in design['subjects']}))
    return result,changes


def separate_static_lean_pairs(design, request, *, limits=None, distances=(), supports=()):
    """Fit shoulder contact without overlapping the standing rigs at their roots."""
    result = deepcopy(design)
    people = {row['id']: row for row in result['subjects'] if row['kind'] == 'human'}
    tracks = result['tracks']
    protected = {row['subject'] for row in supports}
    protected.update(row['subject'] for row in result.get('executionLinks', {}).get('attachments', []))
    distance_pairs = {frozenset((row['subject'], row['target'])) for row in distances}
    changes = []
    for lean in tracks:
        if lean['action'] != 'lean' or lean['start'] > 1e-6:
            continue
        actor, target = people.get(lean['subject']), people.get(lean.get('target'))
        if not actor or not target or actor is target:
            continue
        ids = {actor['id'], target['id']}
        if (ids & protected or frozenset(ids) in distance_pairs
                or source_has_coordinates(request, actor['position'], request)
                or source_has_coordinates(request, target['position'], request)):
            continue
        roots = [row for row in tracks if row['subject'] in ids and row.get('channel') in ('movement', 'posture')]
        if any(row['action'] not in ('idle', 'lean') or row.get('motion') for row in roots):
            continue
        before = actor['position'][:]
        if any(row['subject'] == actor['id'] and math.dist(row['position'], before)>1e-6 for row in roots):
            continue
        delta = [a - b for a, b in zip(before, target['position'])]
        dx, dy, dz = _scene_rotate_xy(delta, -target['yaw'])
        yaw_gap = abs((actor['yaw'] - target['yaw'] + 180) % 360 - 180)
        if abs(dx) <= 1e-6 or abs(dy) > abs(dx) * .5 or abs(dz) > .05 or yaw_gap > 25:
            continue
        # The standard rig's shoulder sphere extends 0.29 + 0.075m from its center.
        spacing = .365 * (actor['size'][0] + target['size'][0])
        if abs(dx) >= spacing - 1e-6:
            continue
        offset = _scene_rotate_xy([math.copysign(spacing - abs(dx), dx), 0, 0], target['yaw'])
        policy = (limits or {}).get(actor['id'], {})
        maximum = policy.get('maxTranslation')
        if policy.get('locked') or (maximum is not None and math.hypot(*offset[:2]) > maximum):
            continue
        after = [a + b for a, b in zip(before, offset)]
        if any(other['id'] not in ids and abs(after[2] - other['position'][2]) <= .05
               and math.dist(after[:2], other['position'][:2]) < .365 * (actor['size'][0] + other['size'][0])
               for other in people.values()):
            continue
        actor['position'] = after
        for row in tracks:
            if row['subject'] == actor['id'] and row.get('position') == before:
                row['position'] = after[:]
        changes.append({'subject': actor['id'], 'target': target['id'], 'field': 'position',
                        'before': before, 'after': after, 'reason': 'initial_shoulder_clearance'})
    return result, changes


def recalculate_relative_execution(design,request):
    """Recompute target-relative paths after placement; absolute paths are untouched."""
    from ..resources.scene_motion import sample_track, face_camera_yaw
    from .scene_execution_audit import source_pass_by_requests, source_stop_dependencies
    from .scene_intent import source_scene_sections
    result=deepcopy(design);objects={s['id']:s for s in result['subjects']};changes=[];warnings=[]
    for travel, gesture, _ in source_stop_dependencies(request, result):
        # A shared full-beat interval comes from parallel channel allocation.
        if (travel['start'], travel['end']) != (gesture['start'], gesture['end']):
            continue
        span = travel['end'] - travel['start']
        if span < 4 / 24:
            continue
        boundary = min(travel['end'] - 1 / 24, max(travel['start'] + 1 / 24,
                       round((travel['start'] + span * .75) * 24) / 24))
        for track, field in ((travel, 'end'), (gesture, 'start')):
            before = deepcopy(track)
            track[field] = boundary
            changes.append({'subject': track['subject'], 'before': before, 'after': deepcopy(track),
                            'reason': 'authored_stop_before_action'})
    for intent in source_pass_by_requests(request, result['subjects']):
        tracks = [row for row in result['tracks'] if row.get('sourceCard') == intent['sourceCard']
                  and row['subject'] == intent['subject'] and row.get('target') in (None, intent['target'])
                  and row['action'] in ('walk', 'run', 'move')]
        if len(tracks) == 1 and (tracks[0].get('motion') or {}).get('mode') != 'pass_by':
            track = tracks[0]
            before = deepcopy(track)
            track.update(target=intent['target'], motion={'mode': 'pass_by', 'reference': 'target',
                         'distance': None, 'evidence': intent['sourceQuote']})
            changes.append({'subject': intent['subject'], 'target': intent['target'], 'before': before,
                            'after': deepcopy(track), 'reason': 'source_pass_by_intent_recovered'})
    lateral_pairs = [track for track in result['tracks'] if track['action'] in ('walk', 'move', 'run')
                     and objects.get(track['subject'], {}).get('kind') == 'human' and not track.get('motionPath')
                     and (track.get('motion') or {}).get('reference') == 'target']
    sections = source_scene_sections(request) if lateral_pairs else []
    for first, second in combinations(lateral_pairs, 2):
        if (first.get('target'), second.get('target')) != (second['subject'], first['subject']) or (
                first['start'], first['end'], first.get('sourceCard'), first.get('sourceBeat')) != (
                second['start'], second['end'], second.get('sourceCard'), second.get('sourceBeat')):
            continue
        pair = (first, second)
        motions = (first['motion'], second['motion'])
        evidence = motions[0].get('evidence')
        if (not evidence or evidence != motions[1].get('evidence') or evidence not in request
                or not re.search(r'옆으로|\bsideways\b|\bside[ -]?step', evidence, re.I)
                or re.search(r'왼쪽|오른쪽|반대|각자|\bleft\b|\bright\b|\bopposite\b|\bseparately\b', evidence, re.I)
                or any(m.get('reference') != 'target' or m.get('mode') not in (None, 'approach', 'slow', 'sideways')
                       for m in motions)
                or any(source_has_coordinates(request, track['position'], request) for track in pair)):
            continue
        # Use a shared axis so the two paths preserve spacing, independent of actor order.
        origins = [sample_track(result, track['subject'], track['start'])['position'] for track in pair]
        dx, dy = (origins[1][i] - origins[0][i] for i in range(2))
        separation = math.hypot(dx, dy)
        if separation < .1 or abs(origins[0][2] - origins[1][2]) > .05:
            continue
        distances = [m['distance'] for m in motions if type(m.get('distance')) in (int, float) and m['distance'] > 0]
        distance = min(distances) if distances else min(.6, (first['end'] - first['start']) * .7)
        if any(abs(d - distance) > .05 for d in distances):
            continue
        axis = (-dy / separation, dx / separation)
        if axis[0] < -1e-6 or abs(axis[0]) <= 1e-6 and axis[1] < 0:
            axis = tuple(-value for value in axis)
        projections = [sum((track['position'][i] - origin[i]) * axis[i] for i in range(2))
                       for track, origin in zip(pair, origins)]
        if min(projections) < -.15 and max(projections) > .15:
            continue
        sign = -1 if sum(projections) < -.15 else 1
        card = first.get('sourceCard')
        local = sections[card]['text'] if type(card) is int and 0 <= card < len(sections) else ''
        after_quote = local.partition(evidence)[2]
        stop = re.search(r'(?:두\s*(?:사람|인물)|\bboth\b|\bthey\b)[^.!?\n]{0,55}'
                         r'(?:멈춰\s*(?:선|섰)|멈춘다|\bstop(?:s|ped)?\b|\bfreeze(?:s)?\b)', after_quote, re.I)
        end = first['end']
        if (stop and not re.search(r'않|없이|말고|\b(?:not|never|without)\b', stop[0], re.I)
                and end - first['start'] >= 1):
            end -= min(1., (end - first['start']) * .2)
        for track, origin in zip(pair, origins):
            before = deepcopy(track)
            track.update(position=[*(origin[i] + sign * axis[i] * distance for i in range(2)), origin[2]],
                         end=end, motion={**track['motion'], 'mode': 'sideways', 'reference': 'absolute'})
            changes.append({'subject': track['subject'], 'before': before, 'after': deepcopy(track),
                            'reason': 'shared_lateral_travel', **({'stopEvidence': stop[0]} if end != before['end'] else {})})
    clauses = re.split(r'[.!?\n]', request)
    for t in result['tracks'][:]:
        if t['action'] not in ('walk','run','move'):continue
        motion=t.get('motion')
        quote = (motion or {}).get('evidence') if isinstance(motion, dict) else None
        matching_clauses = [clause for clause in clauses if quote and quote in clause]
        if (objects.get(t['subject'], {}).get('kind') == 'human' and len(matching_clauses) == 1
                and re.search(r'낮은\s*자세를?\s*유지|몸을\s*(?:낮춘|웅크린)\s*채|'
                              r'\b(?:stay|keep)\w*\s+(?:low|crouched)\b', matching_clauses[0], re.I)
                and not re.search(r'않|말고|\b(?:not|never)\b', matching_clauses[0], re.I)):
            t['locomotionPosture'] = 'crouch'
        if isinstance(motion,dict) and (motion.get('reference')=='absolute' or motion.get('mode') in ('dribble', 'pass_by')):
            continue
        if isinstance(motion,dict) and motion.get('reference')=='target' and t.get('target') not in objects:
            candidates={other.get('target') for other in result['tracks']
                if other['subject']==t['subject'] and other is not t
                and other.get('sourceBeat')==t.get('sourceBeat')
                and other['start']<t['end'] and other['end']>t['start']
                and other.get('target') in objects and other.get('target')!=t['subject']
                and other['action'] in ('point','reach','turn','handshake','push','pull')}
            evidence=motion.get('evidence') or ''
            if not candidates and evidence and evidence in request and re.search(r'다가|접근|\bapproach',evidence,re.I):
                from ..assets.asset_object_bindings import character_role_terms
                for other in result['subjects']:
                    if other['id']==t['subject'] or other['kind']!='human':continue
                    names=[other['id'],*re.split(r'[\s/·,():：]+',other.get('label',''))]
                    if any(len(name)>=2 and not character_role_terms(name) and re.search(
                        r'(?<![A-Za-z가-힣])'+re.escape(name)+r'(?=$|[^A-Za-z가-힣]|[은는이가을를와과]|에게)',evidence,re.I)
                           for name in names):candidates.add(other['id'])
                if len(candidates)>1:
                    origin=sample_track(result,t['subject'],t['start'])['position']
                    # An approach to a named group ends at its nearest boundary,
                    # not through the group at an arbitrary member's centre.
                    nearest=min(candidates,key=lambda ident:math.dist(origin,sample_track(result,ident,t['start'])['position']))
                    changes.append({'subject':t['subject'],'target':nearest,'group':sorted(candidates),
                                    'reason':'source_named_group_nearest_boundary','sourceQuote':evidence})
                    candidates={nearest}
            if len(candidates)==1:
                t['target']=next(iter(candidates))
            else:
                warnings.append({'stage':'movement','subject':t['subject'],
                    'reason':'relative_movement_target_unresolved','candidates':sorted(candidates)})
                continue
        if t.get('target') not in objects:continue
        if not isinstance(motion,dict):
            intent=' '.join(s['description'] for s in result['scenes'] if s.get('sourceBeat')==t.get('sourceBeat'))
            evidence=[v.strip() for v in re.split(r'[\n.!?]+',request) if re.search(r'다가|접근|approach|closer',v,re.I)]
            if len(evidence)!=1 or not re.search(r'closer|approach|다가|접근',intent,re.I):continue
            quote=evidence[0];step=re.search(r'한\s*걸음|one\s+step',quote,re.I)
            amount=re.search(r'(\d+(?:\.\d+)?)\s*(?:m\b|미터)',quote,re.I)
            motion={'reference':'target','distance':.6 if step else float(amount[1]) if amount else None,'evidence':quote}
        if motion.get('reference')!='target' or motion.get('mode') in (
                'backward','sideways','detour','stairs_up','stairs_down','ramp',
                'path_follow','within_area','around_object'):continue
        origin=sample_track(result,t['subject'],t['start'])['position']
        target=sample_track(result,t['target'],t['start'])['position']
        actor=objects[t['subject']];partner=objects[t['target']]
        dx,dy=target[0]-origin[0],target[1]-origin[1];distance=math.hypot(dx,dy)
        clearance=max(.2,(actor['size'][0]+partner['size'][0])*.25+.15)
        evidence=motion.get('evidence') or ''
        following=(motion.get('mode') in ('follow','alongside') or bool(evidence and evidence in request
            and re.search(r'뒤를?\s*따라|따라(?:가|오|서|\s)|\bfollow(?:s|ing)?\b',evidence,re.I)
            and not re.search(r'따라가지\s*않|do\s+not|never',evidence,re.I)))
        if following:
            if distance<=1e-6:
                warnings.append({'stage':'movement','subject':t['subject'],'target':t['target'],
                                 'reason':'follow_initial_spacing_unresolved'})
                continue
            requested=motion.get('distance')
            usable_gap=max(clearance, distance if requested is None else requested)
            if requested is not None and requested<clearance:
                warnings.append({'stage':'movement','subject':t['subject'],'target':t['target'],
                                 'reason':'follow_distance_below_clearance','requested':requested,'resolved':usable_gap})
            target_end=sample_track(result,t['target'],t['end'])['position']
            offset=[(origin[i]-target[i])*usable_gap/distance for i in range(2)]
            endpoint=[target_end[i]+offset[i] for i in range(2)]+[origin[2]]
            before=deepcopy(t);t.update(position=endpoint,motion={**motion,'mode':'alongside' if motion.get('mode')=='alongside' else 'follow','distance':usable_gap})
            changes.append({'subject':t['subject'],'target':t['target'],'before':before,'after':deepcopy(t),
                'reason':'target_follow_path_and_spacing','clearance':clearance})
            continue
        if motion.get('mode')=='retreat':
            requested = motion.get('distance')
            amount = requested if requested is not None else math.dist(origin[:2],t['position'][:2])
            if distance<=1e-6 or amount<=1e-6:
                warnings.append({'stage':'movement','subject':t['subject'],'target':t['target'],
                                 'reason':'retreat_direction_or_distance_unresolved'})
                continue
            endpoint=[origin[0]-dx*amount/distance,origin[1]-dy*amount/distance,origin[2]]
            before=deepcopy(t)
            t.update(position=endpoint,yaw=face_camera_yaw(target,endpoint,t['yaw']))
            changes.append({'subject':t['subject'],'target':t['target'],'before':before,
                            'after':deepcopy(t),'reason':'target_retreat_path'})
            continue
        requested=motion.get('distance')
        # Leave room for an explicitly bounded approach when only inferred initial
        # staging crowded a stationary, unconstrained partner. Never move a locked,
        # supported or independently moving target to manufacture a successful step.
        protected=any(t['target'] in (r['subject'],r['target']) for r in result.get('executionConstraints',{}).get('distances',[]))
        constrained=any(r.get('subject')==t['target'] for r in result.get('spatialContext',{}).get('relations',[]))
        policy=derive_movement_limits(request,result).get(t['target'],{})
        dynamic=any(v['subject']==t['target'] and (v['action'] in ('move','walk','run','fly','jump','sit','lie_down')
            or v['action']=='turn' and v.get('motion')) for v in result['tracks'])
        extra=clearance+requested-distance if isinstance(requested,(int,float)) else 0
        if (0<extra<=2 and distance>1e-6 and not protected and not constrained and not dynamic
                and not policy.get('locked') and policy.get('maxTranslation') is None
                and partner['kind']=='human' and initial_posture_action(partner) is None
                and motion.get('evidence') and motion['evidence'] in request):
            old=partner['position'][:]
            partner['position'][:2]=[partner['position'][0]+dx*extra/distance,partner['position'][1]+dy*extra/distance]
            changes.append({'subject':partner['id'],'before':old,'after':partner['position'][:],
                'reason':'initial_clearance_for_explicit_approach'})
            target=sample_track(result,t['target'],t['start'])['position']
            dx,dy=target[0]-origin[0],target[1]-origin[1];distance=math.hypot(dx,dy)
        available=max(0,distance-clearance)
        # A generated start inside the seat's clearance leaves no visible approach.
        # Keep the seat fixed and adjust only the unanchored opening position.
        if (available <= 1e-6 and distance > 1e-6 and t['start'] == 0
                and t['end'] >= 1 and actor['kind'] == 'human' and partner['kind'] == 'prop'
                and motion.get('distance') is None and motion.get('mode') in (None, 'approach', 'slow')
                and evidence and evidence in request and initial_posture_action(actor) is None
                and not source_has_coordinates(request, origin, request)
                and not any(actor['id'] in (row.get('subject'), row.get('target'))
                            for row in result.get('executionConstraints', {}).get('distances', []))
                and not any(row.get('subject') == actor['id']
                            for row in result.get('spatialContext', {}).get('relations', []))
                and any(row['subject'] == actor['id'] and row['action'] == 'sit' and row.get('target') == partner['id']
                        and row.get('sourceBeat') == t.get('sourceBeat') and row['start'] == t['end']
                        for row in result['tracks'])):
            actor_policy = derive_movement_limits(request, result).get(actor['id'], {})
            if not actor_policy.get('locked') and actor_policy.get('maxTranslation') is None:
                step = .72
                retreat = clearance + step - distance
                staged = [origin[0] - dx * retreat / distance, origin[1] - dy * retreat / distance, origin[2]]
                if all(math.dist(staged[:2], row['position'][:2]) >= (
                        max(actor['size'][:2]) + max(row['size'][:2])) * .25 + .15
                       for row in objects.values() if row['id'] != actor['id']):
                    changes.append({'subject': actor['id'], 'target': partner['id'], 'before': actor['position'][:],
                                    'after': staged[:], 'reason': 'opening_clearance_for_seat_approach'})
                    actor['position'] = origin = staged
                    dx, dy = target[0] - origin[0], target[1] - origin[1]
                    distance = math.hypot(dx, dy)
                    available = distance - clearance
        amount=motion.get('distance');amount=available if amount is None else min(available,max(0,amount))
        endpoint=[origin[0]+dx*amount/max(distance,1e-9),origin[1]+dy*amount/max(distance,1e-9),origin[2]]
        before=deepcopy(t);end=t['end']
        t.update(position=endpoint,motion=deepcopy(motion))
        quote=motion.get('evidence') or ''
        if (motion.get('mode') in ('approach','slow') and quote and quote in request
                and not re.search(r'뒤로|뒷걸음|옆으로|드리프트|backward|sideways|drift',quote,re.I)):
            t['yaw']=face_camera_yaw(origin,target,t['yaw'])
        # Reserve the remainder for a completed stop, without delaying concurrent speech.
        stop=min(end-1/24,t['start']+max(.25,amount/(1.6 if t['action']=='run' else .9)))
        existing_stop = next((row for row in result['tracks'] if row['subject'] == t['subject']
                              and row['action'] == 'idle' and abs(row['start'] - end) < 1e-6
                              and row.get('sourceBeat') == t.get('sourceBeat')
                              and row.get('position') == before.get('position')), None)
        if existing_stop is not None:
            existing_stop['position'] = endpoint[:]
        elif stop-t['start']>=1/24:
            t['end']=stop
            hold={**deepcopy(t),'action':'idle','start':stop,'end':end,'position':endpoint[:],
                  'channel':'movement','motion':None}
            result['tracks'].append(hold)
        for later in sorted(result['tracks'], key=lambda row: row['start']):
            if later['subject'] != t['subject'] or later['start'] < end - 1e-6:
                continue
            if later['action'] not in ('idle','jump'):
                if later.get('channel') in ('movement','posture'):
                    break
                continue
            if (later.get('target') or later.get('motion') or later.get('motionPath')
                    or later['position'] != before['position']
                    or source_has_coordinates(request, later['position'], request)):
                break
            later['position'] = endpoint[:]
        changes.append({'subject':t['subject'],'target':t['target'],'before':before,'after':deepcopy(t),
                        'clearance':clearance,'reason':'target_relative_destination_and_stop'})
        if amount<1e-6:warnings.append({'stage':'movement','subject':t['subject'],'reason':'no_clear_approach_distance'})
    result['tracks'].sort(key=lambda t:t['start'])
    return result,{'status':'performed' if changes else 'not_needed','changes':changes,'warnings':warnings}


def connect_legacy_gaze(design,request):
    """Bounded recovery: source explicitly locks the lower body and says head-turn.

    Targets must already be structured IDs. Never infer gaze from target alone.
    """
    result=deepcopy(design);changes=[]
    lock_match=re.search(r'(?:하체|몸|body).{0,30}(?:방향|direction).{0,20}(?:변경하지|유지|fixed|unchanged)',request,re.I)
    locked=bool(lock_match)
    head_source=bool(re.search(r'고개.{0,30}돌|머리.{0,30}돌|turn.{0,20}head',request,re.I))
    if not locked or not head_source:return result,changes
    objects={s['id']:s for s in result['subjects']}
    for s in result['subjects']:
        initial=s.get('initialState') or {}
        if initial.get('posture')=='sitting' and initial.get('facingTarget'):
            before=initial.get('facingPart')
            initial['facingPart']='head'
            changes.append({'subject':s['id'],'field':'initialState.facingPart','before':before,'after':'head',
                            'sourceQuote':lock_match.group(0),'reason':'source_locked_body_initial_look_is_head'})
    for t in result['tracks']:
        intent=' '.join(s['description'] for s in result['scenes'] if s.get('sourceBeat')==t.get('sourceBeat'))
        if (t.get('tracking') is None and t['action'] in ('idle','speak') and t.get('target') in objects
                and objects[t['target']]['kind']=='human' and re.search(r'head|고개|머리',intent,re.I)):
            before=deepcopy(t)
            t.update(bodyPart='head',tracking='continuous')
            changes.append({'subject':t['subject'],'target':t['target'],'before':before,'after':deepcopy(t),
                            'sourceQuote':lock_match.group(0),'reason':'source_head_turn_uses_structured_target'})
    return result,changes


def restore_source_gaze(design, request):
    from .scene_execution_audit import initial_direction_evidence
    from .scene_intent import source_scene_sections
    from ..resources.scene_motion import scene_is_gaze

    registry = [dict(row, required=True) for row in design['subjects']]
    cards = source_scene_sections(request)
    cues = initial_direction_evidence(request, cards, registry).get('sceneCues', ())
    tracks = list(design['tracks'])
    restored = []
    for card in cues:
        for cue in card['cues']:
            if cue['kind'] != 'gaze':
                continue
            actor, target = cue['actor'], cue['target']
            shots = [row for row in design['scenes'] if row.get('sourceCard') == card['card']]
            if not shots:
                continue
            shot = shots[0]
            active = [row for row in tracks if row['subject'] == actor
                      and row['start'] < shots[-1]['end'] and row['end'] > shot['start']]
            matching = [row for row in active if row.get('target') == target and (
                scene_is_gaze(row) or row['action'] == 'turn' and row.get('bodyPart') is None)]
            if matching:
                scans = [row for row in matching if (row['action'] in ('look_around', 'look_forward', 'head_up', 'head_down')
                         or row['action'] == 'turn' and row.get('bodyPart') is None)
                         and row.get('sourceCard') in (None, card['card'])
                         and not re.search(r'몸(?:을|통을)|\b(?:turn(?:s|ed|ing)? (?:his|her|their) body|full body turn)\b',
                                           cue['sourceQuote'], re.I)]
                explicit_turns = [row for row in matching if row['action'] == 'turn'
                                  and not row.get('tracking') and row.get('bodyPart') in (None, 'head')
                                  and not re.search(r'몸(?:을|통을)|\bfull body turn\b', cue['sourceQuote'], re.I)]
                fixations = explicit_turns or (scans if len(matching) == 1 else [])
                for scan in fixations:
                    replacement = {**scan, 'action': 'turn', 'channel': 'gaze',
                                   'bodyPart': 'head', 'tracking': 'continuous', 'sourceCard': card['card']}
                    tracks[tracks.index(scan)] = replacement
                    restored.append({'subject': actor, 'target': target, 'sourceQuote': cue['sourceQuote'],
                                     'reason': 'source_fixation_replaces_targeted_scan',
                                     'start': scan['start'], 'end': scan['end']})
                continue
            travel = [row for row in active if row.get('target') == target and row['action'] in ('walk','run','move')]
            if not travel:
                timing = re.match(r'^\s*(\d+(?:\.\d+)?)\s*[~–-]\s*(\d+(?:\.\d+)?)\s*초', cue['sourceQuote'])
                if timing:
                    start, end = map(float, timing.groups())
                else:
                    # A source cue following another action belongs to the tail of its card.
                    tail = shots[-1]
                    end = tail['end']
                    start = max(tail['start'], end - min(1.25, (end-tail['start'])/2))
                    if not any(row['action'] in ('idle', 'nod', 'look_forward', 'head_up', 'look_around')
                               and row.get('target') in (None, target) and row['end'] > start for row in active):
                        continue
                    if any(row['start'] < end and start < row['end'] and scene_is_gaze(row)
                           and (row.get('target') not in (None, target) or row['action'] not in ('nod','look_forward','head_up','look_around'))
                           for row in active):
                        continue
                    for row in active:
                        if row['start'] < start < row['end'] and row['action'] in ('nod','look_forward','head_up','look_around'):
                            tracks[tracks.index(row)] = {**row, 'end': start}
                if (not shots[0]['start'] <= start < end <= shots[-1]['end'] + 1e-6
                        or any(row['subject'] == actor and scene_is_gaze(row)
                               and row['start'] < end and start < row['end'] for row in tracks)):
                    continue
                from ..resources.scene_motion import sample_track
                pose = sample_track(design, actor, start)
                tracks.append({'subject':actor, 'target':target, 'action':'turn', 'channel':'gaze',
                               'bodyPart':'head', 'tracking':'continuous', 'position':pose['position'],
                               'yaw':pose['yaw'], 'sourceCard':card['card'], 'start':start, 'end':end})
                restored.append({'subject':actor, 'target':target, 'sourceQuote':cue['sourceQuote'],
                                 'reason':'source_timed_gaze', 'start':start, 'end':end})
                continue
            if len(travel) != 1 or any(scene_is_gaze(row) and row['end'] > travel[0]['end'] for row in active):
                continue
            arrival = travel[0]
            start, end = arrival['end'], shot['end']
            if end - start < 1 / 24:
                continue
            track = {key: arrival[key] for key in ('subject','target','position','yaw','sourceCard','sourceBeat')
                     if key in arrival}
            track.update(action='turn', channel='gaze', bodyPart='head', tracking='continuous',
                         start=start, end=end, sourceCard=card['card'])
            tracks.append(track)
            restored.append({'subject': actor, 'target': target, 'sourceQuote': cue['sourceQuote'],
                             'reason': 'gaze_after_registered_arrival', 'start': start, 'end': end})
    if not restored:
        return design, restored
    return {**design, 'tracks': sorted(tracks, key=lambda row: row['start'])}, restored


def prepare_initial_contacts(design, relations, request):
    """Resolve unambiguous already-seated starts without inventing spatial relations."""
    result, kept, changes = deepcopy(design), deepcopy(relations), []
    people = [s for s in result.get('subjects', []) if s.get('kind') == 'human']
    # A unique declared seat is sufficient evidence; reuse the existing sit solver.
    objects={s['id']:s for s in result.get('subjects',[])}
    for actor in people:
        initial=actor.get('initialState') or {}
        if initial.get('posture')!='sitting' or initial.get('facingPart') is not None:continue
        shared=[r for r in kept if r.get('kind')=='supported_by' and r.get('subject')==actor['id']
            and r.get('evidence') and r['evidence'] in request and re.search(r'나란히|side.by.side',r['evidence'],re.I)]
        if len(shared)!=1:continue
        seat=shared[0]['target'];partner=initial.get('facingTarget')
        if seat not in objects or not any(r.get('subject')==partner and r.get('target')==seat and r.get('kind')=='supported_by' for r in kept):continue
        before=actor['yaw'];actor['yaw']=objects[seat]['yaw'];initial['facingPart']='head'
        for track in result['tracks']:
            if track['subject']==actor['id'] and track['yaw']==before and track['action']!='turn':track['yaw']=actor['yaw']
        changes.append({'subject':actor['id'],'field':'initialState.facingPart','before':None,'after':'head',
            'reason':'side_by_side_seating_uses_head_gaze','sourceQuote':shared[0]['evidence']})
        if actor['yaw']!=before:
            changes.append({'subject':actor['id'],'field':'yaw','before':before,'after':actor['yaw'],
                'reason':'shared_seat_body_orientation','sourceQuote':shared[0]['evidence']})
    for relation in kept[:]:
        quote=relation.get('evidence')
        actor=objects.get(relation.get('subject'),{})
        if (relation.get('kind')!='supported_by' or actor.get('kind')!='human'
                or initial_posture_action(actor)!='sit'
                or not isinstance(quote,str) or not quote or quote not in str(request or '')):
            continue
        target=objects.get(relation.get('target'),{})
        between=re.search(r'사이에\s*두고|\b(?:sitting|seated)\b.*\bacross\b.*\bfrom\b',quote,re.I)
        at_table=(scene_prop_parts(target.get('label'))==CATALOG['table'][1]
                  and re.search(r'앉|\b(?:sitting|seated|sit)\b',quote,re.I))
        explicit_support=re.search(r'위에|위에서|걸터앉|\b(?:on|atop)\s+(?:top\s+of\s+)?'
                                   r'(?:the\s+)?(?:table|desk)\b|\bon\s+top\b|\bsupported\s+by\b',quote,re.I)
        if (between or at_table) and not explicit_support:
            kept.remove(relation)
            changes.append({'relation':relation,'reason':('between_is_not_support_contact' if between
                            else 'work_surface_is_not_seat_support'),
                'status':'rejected_relation','sourceQuote':quote})
    added=False
    for actor in people:
        if (actor.get('initialState') or {}).get('posture')!='sitting':continue
        initial=[t for t in result.get('tracks',[]) if t['subject']==actor['id'] and t['start']==0]
        if any(t['action'] in ('sit','stand_up','walk','run','move','jump','fly','lie_down','lie_prone','kneel') for t in initial):continue
        seats=list(dict.fromkeys(r.get('target') for r in kept if r.get('subject')==actor['id']
            and r.get('kind')=='supported_by' and r.get('target') in objects
            and any(scene_prop_parts(objects[r['target']].get('label'))==CATALOG[k][1]
                    for k in ('chair','bench','sofa','bed'))))
        if len(seats)!=1:continue
        if any(t['action'] in ('lean', 'bend') for t in initial):
            actor['initialState']['supportTarget'] = seats[0]
            continue
        end=min((t['end'] for t in initial),default=result['scenes'][0]['end'])
        rise=min((t['start'] for t in result.get('tracks',[]) if t['subject']==actor['id']
                  and t['action']=='stand_up'),default=end)
        end=min(end,rise)
        if end < 1/24:continue
        result['tracks'].append({'subject':actor['id'],'action':'sit','channel':'posture',
            'start':0,'end':end,'position':actor['position'][:],'yaw':actor['yaw'],
            'target':seats[0],'initialPosture':True})
        changes.append({'subject':actor['id'],'target':seats[0],'reason':'initial_state_uses_declared_seat'})
        added=True
    if added:
        from .scene_correction import correct_scene
        result,repair=correct_scene(result)
        changes.extend(repair['changes'])
        result['tracks'].sort(key=lambda t:t['start'])
        people=[s for s in result['subjects'] if s['kind']=='human']
    # Structured initial poses identify actors directly; no cast-size heuristic is needed.
    for actor in people:
        posture = initial_posture_action(actor)
        initial_tracks = [t for t in result.get('tracks',[]) if t['subject']==actor['id']
                          and t['start']==0 and t['action']==posture]
        if posture and len(initial_tracks)==1:
            track=initial_tracks[0]
            before=actor['position'][:]
            actor['position']=track['position'][:]
            track['initialPosture']=True
            changes.append({'subject':actor['id'],'field':'initialPosture','before':before,
                            'after':actor['position'][:],'reason':'structured_initial_posture'})
    if changes or any((p.get('initialState') or {}).get('posture') is not None for p in people):
        return result, kept, {'changes':changes}
    # With several people, an unqualified sentence does not identify who sits.
    if len(people) != 1:
        return result, kept, {'changes': changes}
    sentences = re.split(r'[.!?\n]+', str(request or ''))
    seated = any(re.search(r'(?:앉아|앉은\s*(?:채|상태)|앉아\s*있|\bseated\b|\bsitting\b)', s, re.I)
                 and not re.search(r'(?:앉기\s*전|앉으려|앉았다가|앉아\s*일어나|sit\s+down)', s, re.I)
                 for s in sentences)
    if not seated:
        return result, kept, {'changes': changes}
    actor = people[0]
    tracks = [t for t in result.get('tracks', []) if t.get('subject') == actor.get('id') and t.get('action') == 'sit' and t.get('start') == 0]
    if len(tracks) != 1:
        return result, kept, {'changes': changes}
    track = tracks[0]
    if not any(s.get('id') == track.get('target') and s.get('kind') == 'prop' for s in result.get('subjects', [])):
        return result, kept, {'changes': changes}
    related = [r for r in kept if isinstance(r, dict) and r.get('subject') == actor['id'] and r.get('target') == track['target']]
    directional = re.compile(r'앞|뒤|왼쪽|오른쪽|좌측|우측|\b(?:front|behind|left|right)\b', re.I)
    # Preserve any actual positional instruction; it may require a transition.
    if any(directional.search(str(r.get('evidence') or '')) for r in related):
        return result, kept, {'changes': changes}
    for r in related:
        if r.get('scope') == 'initial' and r.get('evidence') and r['evidence'] in str(request or ''):
            kept.remove(r)
            changes.append({'relation': r, 'reason': 'contact_evidence_does_not_specify_relative_position'})
        else:
            return deepcopy(design), deepcopy(relations), {'changes': []}
    before = actor['position'][:]
    actor['position'] = track['position'][:]
    track['initialPosture'] = True
    changes.append({'subject': actor['id'], 'field': 'initialPosture', 'before': before,
                    'after': actor['position'][:], 'reason': 'explicit_initial_seated_state'})
    return result, kept, {'changes': changes}


def build_anchor_catalog(design):
    """Approximate local-space anchors, not evaluated Blender mesh geometry."""
    catalog = {}
    for obj in design.get('subjects', []):
        ident = obj.get('id')
        if not ident:
            continue
        if obj.get('kind') == 'human':
            points = {'feet': [0, 0, 0], 'pelvis': [0, 0, .93],
                      'left_hand': [-.32, 0, .94], 'right_hand': [.32, 0, .94],
                      'head': [0, 0, 1.76]}
        else:
            points = {'base': [0, 0, 0], 'center': [0, 0, .5], 'top': [0, 0, 1]}
            points.update(scene_anchor_definitions(obj))
        catalog[ident] = {'source': 'estimated', 'coordinateSystem': 'local_normalized' if obj.get('kind') != 'human' else 'local_rig', 'points': points}
    return catalog


def build_dependency_graph(design, relations):
    objects = {obj['id']: [] for obj in design.get('subjects', []) if obj.get('id')}
    def add(parent, child):
        if parent in objects and child in objects and child not in objects[parent]:
            objects[parent].append(child)
    for relation in relations:
        if isinstance(relation, dict):
            add(relation.get('target'), relation.get('subject'))
    for track in design.get('tracks', []):
        add(track.get('target'), track.get('subject'))
    for link in design.get('initialOwnership',[]):add(link['owner'],link['prop'])
    cameras = {str(i): list(scene.get('camera', {}).get('focus') or [])
               for i, scene in enumerate(design.get('scenes', []))}
    return {'objects': objects, 'cameras': cameras}


def derive_movement_limits(text, design):
    # Only lock human roots when the user explicitly requires people to stay put.
    if re.search(r'(?:인물|캐릭터|멤버|사람).{0,20}위치.{0,12}(?:고정|유지)', str(text or ''), re.S):
        return {obj['id']: {'locked': True} for obj in design.get('subjects', [])
                if obj.get('kind') == 'human' and obj.get('id')}
    return {}


def apply_relations(design, relations, *, limits=None):
    result = deepcopy(design)
    subjects = {s.get('id'): s for s in result.get('subjects', [])}
    tracks = result.get('tracks', [])
    corrections = []
    limits = limits or {}
    origins = {ident: obj['position'][:] for ident, obj in subjects.items()}
    constraints = []
    for r in relations:
        if not isinstance(r, dict):
            raise RelationError('객체 관계가 올바른 형식이 아닙니다.')
        a, b, kind, scope = r.get('subject'), r.get('target'), r.get('kind'), r.get('scope')
        if a not in subjects or b not in subjects or a == b:
            raise RelationError('객체 관계의 대상 ID가 없거나 중복됩니다: ' + str((a, b)))
        if kind not in _RELATIONS or scope not in ('initial', 'entire'):
            raise RelationError('지원하지 않는 객체 관계 또는 적용 구간입니다: ' + str((kind, scope)))
        axis, sign = _RELATIONS[kind]
        reference = r.get('referenceFrame', 'world')
        direction = [1. if i == axis else 0. for i in range(3)]
        if reference == 'screen':
            shots = result.get('scenes', [])
            if not shots:
                raise RelationError('화면 관계를 계산할 기준 카메라가 없습니다.')
            angle = math.radians(shots[0]['camera'].get('azimuth', 0))
            direction = [-math.cos(angle), math.sin(angle), 0] if axis == 0 else [math.sin(angle), math.cos(angle), 0]
        elif reference == 'object':
            angle = math.radians(subjects[b].get('yaw', 0))
            direction = [math.cos(angle), math.sin(angle), 0] if axis == 0 else [-math.sin(angle), math.cos(angle), 0]
        elif reference != 'world':
            raise RelationError('지원하지 않는 공간 기준입니다: ' + str(reference))
        constraints.append((a, b, direction, sign, scope, kind, reference))
    def points(key, scope):
        values = [subjects[key]['position']]
        if scope == 'entire':
            values += [t['position'] for t in tracks if t.get('subject') == key and isinstance(t.get('position'), list)]
        return values
    for _ in range(max(1, len(constraints) * 4)):
        changed = False
        for a, b, direction, sign, scope, kind, reference in constraints:
            ap, bp = points(a, scope), points(b, scope)
            # A conservative envelope keeps a persistent relation across all keyframes.
            half_a = sum(abs(d)*v for d,v in zip(direction, subjects[a].get('size', [1,1,1]))) / 2
            half_b = sum(abs(d)*v for d,v in zip(direction, subjects[b].get('size', [1,1,1]))) / 2
            def projection(p): return sum(d*v for d,v in zip(direction,p))
            gap = max(.2, half_a + half_b + .1)
            limit = (min(projection(p) for p in bp) - gap) if sign < 0 else (max(projection(p) for p in bp) + gap)
            extreme = max(projection(p) for p in ap) if sign < 0 else min(projection(p) for p in ap)
            delta = min(0, limit - extreme) if sign < 0 else max(0, limit - extreme)
            if abs(delta) > 1e-7:
                policy = limits.get(a, {})
                if policy.get('locked'):
                    raise RelationError('고정된 객체는 관계 보정을 위해 이동할 수 없습니다: ' + str(a))
                proposed = subjects[a]['position'][:]
                proposed = [v+d*delta for v,d in zip(proposed,direction)]
                distance = math.dist(proposed, origins[a])
                maximum = policy.get('maxTranslation')
                if maximum is not None and (type(maximum) not in (int, float) or not math.isfinite(maximum) or maximum < 0 or distance > maximum + 1e-7):
                    raise RelationError('객체 관계 보정이 허용 이동 범위를 초과합니다: ' + str(a))
                for p in ap:
                    p[:] = [v+d*delta for v,d in zip(p,direction)]
                    if any(not math.isfinite(v) or abs(v) > 50 for v in p):
                        raise RelationError('객체 관계를 허용 좌표 범위에서 만족할 수 없습니다: ' + str((a,b,kind)))
                corrections.append({'subject': a, 'target': b, 'kind': kind, 'direction': direction, 'referenceFrame': reference, 'offset': round(delta,4)})
                changed = True
        if not changed:
            return result, {'relations': deepcopy(relations), 'corrections': corrections, 'status': 'passed',
                            'anchors': build_anchor_catalog(result),
                            'dependencies': build_dependency_graph(result, relations), 'limits': deepcopy(limits)}
    raise RelationError('객체 관계가 서로 충돌하거나 보정 후에도 유지되지 않습니다.')


def reconcile_relations(design, relations, *, limits=None):
    """Apply relations, recompute known dependent poses and recheck constraints."""
    from .scene_correction import correct_scene
    adjusted, report = apply_relations(design, relations, limits=limits)
    if not report['corrections']:
        report['dependencyCorrections'] = []
        return adjusted, report
    root_changes=_reanchor_inherited_roots(adjusted,{s['id']:s['position'][:] for s in design['subjects']})
    # An occupied initial seat and its actor form one placement unit. Carry the
    # seat's offset with the corrected actor before rerunning the existing sit fit.
    originals={s['id']:s for s in design['subjects']}
    objects={s['id']:s for s in adjusted['subjects']}
    for seat in adjusted['subjects']:
        occupants=list(dict.fromkeys(t['subject'] for t in adjusted['tracks'] if t['action']=='sit'
            and t.get('initialPosture') and t.get('target')==seat['id']))
        if not occupants:continue
        offsets=[[objects[a]['position'][i]-originals[a]['position'][i] for i in range(2)] for a in occupants]
        if any(math.dist(offsets[0],d)>1e-6 for d in offsets[1:]):
            raise RelationError('공유 좌석의 초기 착석 위치 보정이 서로 충돌합니다.')
        delta=offsets[0]
        if any(abs(v)>1e-6 for v in delta):
            desired=[v+d for v,d in zip(originals[seat['id']]['position'][:2],delta)]
            displacement=[v-p for v,p in zip(desired,seat['position'][:2])]
            policy=(limits or {}).get(seat['id'],{})
            maximum=policy.get('maxTranslation')
            if ((policy.get('locked') and math.dist(desired,originals[seat['id']]['position'][:2])>1e-6)
                    or (maximum is not None and math.dist(desired,originals[seat['id']]['position'][:2])>maximum+1e-6)):
                raise RelationError('초기 착석 보정이 좌석의 허용 이동 범위를 초과합니다.')
            for row in [seat]+[t for t in adjusted['tracks'] if t['subject']==seat['id']]:
                row['position'][:2]=[v+d for v,d in zip(row['position'][:2],displacement)]
            report.setdefault('seatCorrections',[]).append({'subject':seat['id'],'occupants':occupants,
                'offset':delta,'reason':'occupied_initial_seat_follows_placement'})
    dependent, dependent_report = correct_scene(adjusted)
    _, recheck = apply_relations(dependent, relations, limits=limits)
    if recheck['corrections']:
        raise RelationError('의존 동작을 재계산하면 객체 관계가 다시 위반됩니다.')
    report['dependencyCorrections'] = root_changes+dependent_report['changes']
    report['dependencyWarnings'] = dependent_report['warnings']
    report['anchors'] = build_anchor_catalog(dependent)
    report['dependencies'] = build_dependency_graph(dependent, relations)
    return dependent, report
