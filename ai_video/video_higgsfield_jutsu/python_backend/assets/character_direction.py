"""Persistent cast identity and bounded, provider-independent character direction."""

import hashlib
import json
import logging
import math
import re
from copy import deepcopy
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

# Compatibility exports; implementations are owned by character_voice.
from ..audio.character_voice import (default_voice_profile, declared_voice_age, voice_age_direction, direction_schema,
                              validate_direction, direction_prompt, prepare_character_direction,
                              preserve_character_direction)


def _identity_sheet_boundaries(gray):
    """Recognize two near-continuous separators in a registered three-panel view."""
    import numpy as np

    height, width = gray.shape
    if width < height * 1.35:
        return []
    edge = np.abs(np.diff(gray.astype(np.int16), axis=1))
    score = edge.mean(axis=0)
    coverage = (edge >= 8).mean(axis=0)
    bounds = []
    for center in (width / 3, 2 * width / 3):
        radius = max(2, round(width * .025))
        columns = range(round(center) - radius, round(center) + radius)
        candidates = [i for i in columns if score[i] >= 22 and coverage[i] >= .85]
        if not candidates:
            return []
        bounds.append(max(candidates, key=score.__getitem__) + 1)
    return [0, *bounds, width]


def _identity_sheet_closeup(groups, boundaries):
    """Choose a dominant close-up only when every other detection is in another panel."""
    boxes = [max(group, key=lambda box: box[2] * box[3]) for group in groups]
    panels = [
        next((left for left, right in zip(boundaries, boundaries[1:])
              if left + 2 <= x and x + w <= right - 2), None)
        for x, _, w, _ in boxes
    ]
    if None in panels or len(set(panels)) != len(boxes):
        return None
    largest, runner_up, *_ = sorted(boxes, key=lambda box: box[2] * box[3], reverse=True)
    if largest[2] * largest[3] >= 4 * runner_up[2] * runner_up[3]:
        return largest
    return None


def project_identity_references(assets,timeline,bindings,directory, *, subjects=(), preserve_sheet_panel=False):
    """Derived head references avoid showing a superseded garment to the generator.

    A verified sheet with a unique face can be projected per registered actor.
    Ordinary single-view assets in a multi-character video keep their full image.
    """
    characters = {row['id'] for row in subjects if row.get('kind') == 'human' and row.get('id')}
    character_assets = {asset['id'] for asset in assets if asset.get('role') == 'character' and asset.get('id')}
    linked = [row for row in bindings or () if row.get('status') == 'linked']
    characters.update(ident for row in linked if character_assets.intersection(row.get('assetIds', ()))
                      for ident in row.get('objectIds', ()) if ident)
    multi = len(characters) > 1

    import cv2
    result=[];report=[]
    changed={s['object'] for s in (timeline or {}).get('states',[])
             if (s.get('appearance') or {}).get('clothing') and s.get('appearanceAuthority') != 'registered_asset'}
    classifier=None
    for asset in assets:
        links=[b for b in linked if asset.get('id') in b.get('assetIds',[])]
        roots=list(dict.fromkeys(i for b in links for i in b.get('objectIds',[])))
        if (asset.get('wornStyleReferenceId') or asset.get('role')!='character'
                or asset.get('characterLayout','single')!='single'
                or len(roots)!=1 or directory is None):
            result.append(asset)
            if directory is None and multi and asset.get('id') in character_assets:
                report.append({'assetId':asset['id'],'status':'skipped','reason':'multiple_scene_characters',
                               'characterCount':len(characters),'sourceUnchanged':True})
            continue
        record={'assetId':asset['id'],'objectId':roots[0],'status':'unverified','sourceUnchanged':True}
        image=cv2.imread(str(asset['path']))
        if image is None:
            record['reason']='image_unreadable';report.append(record);result.append(asset);continue
        gray = cv2.cvtColor(image,cv2.COLOR_BGR2GRAY)
        boundaries = _identity_sheet_boundaries(gray)
        if not boundaries and (multi or roots[0] not in changed):
            if multi:
                report.append({**record,'status':'skipped','reason':'multiple_scene_characters',
                               'characterCount':len(characters)})
            result.append(asset)
            continue
        if classifier is None:classifier=cv2.CascadeClassifier(cv2.data.haarcascades+'haarcascade_frontalface_default.xml')
        if classifier.empty():record['reason']='face_detector_unavailable';report.append(record);result.append(asset);continue
        boxes=[list(map(int,b)) for b in classifier.detectMultiScale(gray,
            scaleFactor=1.1,minNeighbors=5,minSize=(48,48))]
        groups=[]
        for box in boxes:
            x,y,w,h=box;cluster=None
            for group in groups:
                a,b,c,d=group[0];intersection=max(0,min(x+w,a+c)-max(x,a))*max(0,min(y+h,b+d)-max(y,b))
                if intersection/max(1,w*h+c*d-intersection)>.25 and abs(x+w/2-a-c/2)<max(w,c)*.2:
                    cluster=group;break
            if cluster is None:groups.append([box])
            else:cluster.append(box)
        closeup = (_identity_sheet_closeup(groups, boundaries)
                   if len(groups) > 1 and boundaries and roots[0] in changed else None)
        if len(groups) != 1 and closeup is None:
            record.update(reason='face_identity_ambiguous',faceGroups=len(groups));report.append(record);result.append(asset);continue
        x,y,w,h=closeup or min(groups[0],key=lambda b:(b[1],-b[2]*b[3]))
        height,width=image.shape[:2]
        crop=[max(0,int(x-w*.35)),max(0,int(y-h*.35)),min(width,int(x+w*1.35)),min(height,int(y+h*1.08))]
        if boundaries:
            panel = next(((left, right) for left, right in zip(boundaries, boundaries[1:])
                          if left+2 <= x and x+w <= right-2), None)
            if not panel:
                record['reason']='face_crosses_sheet_boundary';report.append(record);result.append(asset);continue
            left, right = panel
            crop = ([max(crop[0], left+2), crop[1], min(crop[2], right-2), crop[3]]
                    if roots[0] in changed and not preserve_sheet_panel else [left+2, 0, right-2, height])
        pixels=image[crop[1]:crop[3],crop[0]:crop[2]]
        if min(pixels.shape[:2])<96:
            record['reason']='identity_pixels_insufficient';report.append(record);result.append(asset);continue
        if min(pixels.shape[:2])<240:
            scale=240/min(pixels.shape[:2]);pixels=cv2.resize(pixels,None,fx=scale,fy=scale)
        source_sha=hashlib.sha256(Path(asset['path']).read_bytes()).hexdigest()
        token=hashlib.sha256((source_sha+json.dumps(crop)).encode()).hexdigest()[:20]
        output=Path(directory)/('identity-'+token+'.png');output.parent.mkdir(parents=True,exist_ok=True)
        if not cv2.imwrite(str(output),pixels):raise OSError('Derived identity reference could not be saved')
        derived_sha=hashlib.sha256(output.read_bytes()).hexdigest()
        result.append({**asset,'path':output,'mediaType':'image/png','sha256':derived_sha,
            'width':pixels.shape[1],'height':pixels.shape[0],'sourceSha256':source_sha})
        record.update(status='identity_only',sourceCrop=crop,sourceSize=[width,height],
            sourceSha256=source_sha,derivedSha256=derived_sha,
            reason=('full_character_sheet_panel' if boundaries and preserve_sheet_panel else
                    'dominant_closeup_from_character_sheet' if closeup else
                    'single_view_from_character_sheet' if boundaries else 'explicit_wardrobe_override'),
            originalRegisteredAssetId=asset['id'])
        report.append(record)
    return result,report


def _named_style_field(field, humans):
    from ..scene.scene_relations import object_reference_candidates

    name, _, key = field.strip().rpartition(' ')
    attribute = style_attribute(key)
    if not name or not attribute:
        return None
    # Labels can contain a role and its ordinal, while the user writes the
    # role alone with different spacing. Only a unique registered match counts.
    candidates = object_reference_candidates(humans, name)
    if not candidates:
        compact = ''.join(name.split()).casefold()
        for subject in humans:
            words = subject.get('label', '').casefold().split()
            prefixes = {''.join(words[:i]) for i in range(1, len(words) + 1)}
            if compact in prefixes:
                candidates.add(subject['id'])
    if len(candidates) == 1:
        return next(iter(candidates)), attribute
    return None


def _inline_wardrobe_evidence(text, humans):
    from .asset_object_bindings import character_role_terms
    from ..scenario.sections import inline_wardrobe_assignments, mask_dialogue

    wardrobe = {}
    for assignment in inline_wardrobe_assignments(text):
        wearer, number = assignment['wearer'].split()
        gender = 'female' if wearer in ('여자', '여성') else 'male'
        expected_id = f'requested_{gender}_{number}'
        named = (_named_style_field(f'{expected_id} 의상', humans)
                 or _named_style_field(f"{assignment['wearer']} 의상", humans))
        if named:
            wardrobe.setdefault(named[0], set()).add(assignment['clothing'])
    prose = re.sub(r'^[-*]\s+', '', mask_dialogue(text).strip())
    prose = re.sub(r'^(?:행동(?: 및 상황)?|개요)\s*[:：]\s*', '', prose)
    for clause in re.split(r'[,，.;。]', prose):
        if re.search(r'않|말고|흉내|척|경우|대신|아니', clause):
            continue
        wearing = re.match(
            r'^\s*(?P<clothing>[\w-]+(?:[ \t]+[\w-]+){0,3}?)(?:을|를)\s*'
            r'(?P<verb>차려입은|입은|착용한|한)\s+'
            r'(?:(?P<count>두|세|네|[1-9]\d*)\s*(?:명의?\s*)?)?'
            r'(?P<role>남자|남성|여자|여성)(?:들)?'
            r'(?:은|는|이|가|와|과|도)?(?=\s|$)', clause)
        if not wearing or re.match(r'\s*\d', clause[wearing.end():]):
            continue
        if wearing['verb'] == '한' and not re.search(r'(?:복장|의상|옷|차림|코스튬|착장)$', wearing['clothing']):
            continue
        if re.search(r'(?:에서|에게|한테|보며|하면서)\s', wearing['clothing']):
            continue
        role = character_role_terms(wearing['role'])
        candidates = [subject['id'] for subject in humans if role and role <= character_role_terms(
            subject['id'] + ' ' + subject.get('label', ''))]
        count = wearing['count']
        expected = int(count) if count and count.isdigit() else {None: 1, '두': 2, '세': 3, '네': 4}[count]
        if len(candidates) == expected:
            for ident in candidates:
                wardrobe.setdefault(ident, set()).add(wearing['clothing'])
    return [(ident, next(iter(values))) for ident, values in wardrobe.items() if len(values) == 1]


def _filter_unconfirmed_style_defaults(design, humans, asset_objects, sources, notes, *, common_footer=False):
    from ..scene.scene_intent import source_scene_sections

    aliases = {}
    for subject in humans:
        for name in (subject['id'], subject.get('label', '')):
            if name:
                key = re.sub(r'\s+', '', name).casefold()
                aliases.setdefault(key, set()).add(subject['id'])
    role_clothing = {}
    named_styles = set()
    source_lines = []
    for source in sources:
        if not source:
            continue
        scenes = source_scene_sections(source)
        opening = source[:source.find(scenes[0]['text'])] + scenes[0]['text'] if scenes else source
        if common_footer and scenes:
            end = source.find(scenes[-1]['text']) + len(scenes[-1]['text'])
            for section in re.split(r'(?m)(?=^##[ \t]+)', source[end:]):
                if re.match(r'^##[ \t]+(?:기본 설정|캐릭터(?: 및 보이스)?)[ \t]*\r?\n', section):
                    opening += '\n' + section
        for row in opening.splitlines():
            field = re.fullmatch(r'(?:[-*]\s+)?([^:：]+)[:：]\s*(.+)', row.strip().replace('**', ''))
            if field and (named := _named_style_field(field[1], humans)):
                named_styles.add((*named, field[2].strip().casefold()))
            named_styles.update((ident, 'clothing', clothing.casefold())
                                for ident, clothing in _inline_wardrobe_evidence(row, humans))
        prose = re.sub(r'"[^"\\]*(?:\\.[^"\\]*)*"|“[^”]*”|‘[^’]*’', '', opening)
        # A localized role can itself identify the wearer ("… 복장 여자").
        # Require both that exact role and an explicit wearing statement in the
        # opening. Retain only the garment actually named by the user.
        roles = {}
        for subject in humans:
            role = subject.get('label', '').partition('(')[0].strip()
            if role:
                roles.setdefault(role, []).append(subject['id'])
        for role, owners in roles.items():
            if len(owners) != 1:
                continue
            role_words = re.sub(r'\s*복장', '복', role).split()
            for match in re.finditer(r'(?<!\w)([\w-]+)(?:을|를)\s*(?:입(?:고|은)|착용한)', prose):
                garment = match[1]
                if garment not in role_words or re.match(r'\s*(?:있지\s*)?않', prose[match.end():]):
                    continue
                literal_role = re.search(r'(?<!\w)' + re.escape(role) + r'(?=[:：\s]|$)', opening)
                wearing_role = (role.startswith(garment + ' ') and re.match(
                    r'\s+' + re.escape(role[len(garment):].strip()) + r'(?=[은는이가와과\W]|$)', prose[match.end():]))
                if literal_role or wearing_role:
                    role_clothing.setdefault(owners[0], set()).add(garment)
        for line in re.split(r'[\r\n]+|(?<=[.!?。])\s+', prose):
            if not line.strip() or re.search(r'입지\s*않|착용하지|하지\s*(?:않|말)|\b(?:not|without)\b', line, re.I):
                continue
            names = set()
            for alias, subjects in aliases.items():
                pattern = r'(?<![\w])' + r'\s*'.join(map(re.escape, alias))
                if re.search(pattern + r'(?=(?:은|는|이|가|의)?(?:\W|$))', line, re.I):
                    names.update(subjects)
            if not names and len(humans) == 1:
                names = {humans[0]['id']}
            if len(names) == 1:
                source_lines.append((next(iter(names)), line.casefold()))

    scenes = design.get('beats', design.get('scenes', []))
    for owner in (design, *scenes[:1]):
        for row in owner.get('appearanceDefaults', []):
            ident = row.get('subject')
            if ident not in asset_objects:
                continue
            kept = []
            for attribute in row.get('attributes', []):
                value = str(attribute.get('value') or '').strip().casefold()
                pattern = r'(?<!\w)' + re.escape(value) + r'(?=\W|$|[은는이가을를의와과로])'
                style = style_attribute(attribute.get('name'))
                if not style or (ident, style, value) in named_styles or (value and any(
                    ident == actor and re.search(pattern, line) for actor, line in source_lines
                )):
                    kept.append(attribute)
                elif (style_attribute(attribute.get('name')) == 'clothing'
                      and len(role_clothing.get(ident, ())) == 1
                      and (garment := next(iter(role_clothing[ident]))) in value.split()):
                    kept.append({**attribute, 'value': garment})
                else:
                    notes.append({'reason': 'asset_style_default_retained', 'subject': ident,
                                  'ignoredAttribute': deepcopy(attribute)})
            row['attributes'] = kept
        if 'appearanceDefaults' in owner:
            owner['appearanceDefaults'] = [row for row in owner['appearanceDefaults'] if row.get('attributes')]


_WARDROBE_START_HERE = re.compile(r'^이\s*(?:씬|장면)\s*부터\s*(?=의상)')
_WARDROBE_LABEL = re.compile(r'^(?:공통\s*)?(?:[^():：\n]+\s+)?의상\s*[:：(]')
_PARENTHETICAL_WARDROBE = re.compile(
    r'^(?:공통\s*)?의상\s*\(([^()]*(?:\([^()]*\)[^()]*)*)\)\s*(?:[:：]\s*(.+))?$'
)


def recover_authored_appearance(design, request, *, change_sources=None, asset_objects=(), common_footer=False):
    """Recover explicit wardrobe and hairstyle fields without guessing identities.

    A shared wardrobe declaration is a baseline, including a trailing common
    field. Explicit scene changes retain their existing persistent precedence.
    Source and execution contracts remain immutable; callers retain the receipts.
    """
    from .asset_object_bindings import character_role_terms
    from ..scene.object_union import gendered_cast_role
    from ..scene.scene_relations import object_reference_candidates
    from ..scene.scene_intent import source_quote_match, source_scene_sections
    result=deepcopy(design);notes=[]
    humans=[s for s in result.get('subjects',[]) if s.get('kind')=='human']
    if asset_objects:
        _filter_unconfirmed_style_defaults(result, humans, set(asset_objects),
                                           (request, *(change_sources or ())), notes,
                                           common_footer=common_footer)
    sections=source_scene_sections(request)
    cards_by_line = {}
    for index, section in enumerate(sections):
        for entry in section['text'].splitlines():
            cards_by_line.setdefault(entry.strip(), set()).add(index)
    def wearers_for_label(label):
        matches = object_reference_candidates(humans, label)
        if not matches and (lettered := gendered_cast_role(label)):
            gender, ordinal = lettered
            ident = f'requested_{gender}_{ordinal}'
            matches = {subject['id'] for subject in humans if subject['id'] == ident
                       and re.fullmatch(r'(?:여자|여성|남자|남성)\s*' + str(ordinal), subject.get('label', ''))}
            return sorted(matches) if len(matches) == 1 else []
        if not matches:
            role = character_role_terms(label)
            matches = {subject['id'] for subject in humans if role and role <=
                       character_role_terms(subject.get('label', '')+' '+subject['id'])}
        return sorted(matches) if len(matches) == 1 else []

    def wardrobe_assignments(value):
        assignments = {}
        # Split wearer entries, while leaving qualifiers inside parentheses intact.
        for entry in re.split(r'[,;，](?![^()]*\))', value):
            pair = re.fullmatch(r'\s*([^:：()]+?)\s*(?:[:：]\s*(.+)|\(([^()]+)\))\s*', entry)
            if not pair:
                return {}
            wearers = wearers_for_label(pair[1].strip())
            if not wearers:
                return {}
            assignments.setdefault(wearers[0], set()).add((pair[2] or pair[3]).strip())
        return {ident: next(iter(values)) for ident, values in assignments.items() if len(values) == 1}

    def appearance_lines():
        lines = str(request or '').splitlines()
        consumed = set()
        for index, original in enumerate(lines):
            if not original.strip() or index in consumed:
                continue
            line = re.sub(r'^[-*]\s+', '', original.replace('**', '').strip())
            line = _WARDROBE_START_HERE.sub('', line)
            parenthetical = _PARENTHETICAL_WARDROBE.fullmatch(line)
            inline = re.fullmatch(r'(?:공통\s*)?의상\s*[:：]\s*(.+)', line)
            if parenthetical or inline:
                if parenthetical and parenthetical[2]:
                    value = f'{parenthetical[1]}: {parenthetical[2]}'
                else:
                    value = (parenthetical or inline)[1]
                assignments = wardrobe_assignments(value)
                if assignments:
                    for ident, clothing in assignments.items():
                        yield original, f'{ident} 의상: {clothing}'
                    continue
                if parenthetical and not parenthetical[2] and not re.search(r'[:：,;，()]', value):
                    yield original, f'의상: {value}'
                    continue
            header = re.fullmatch(r'(?:공통\s*)?([^:：]+)[:：]', line)
            attribute = style_attribute(header[1]) if header else None
            if header and (attribute or _named_style_field(header[1], humans)) and index + 1 < len(lines):
                assignments = []
                if attribute:
                    for row_index in range(index + 1, len(lines)):
                        row = re.fullmatch(r'(?:[-*]\s+)?([^:：]+?)\s*[:：]\s*([^:："“”]+)',
                                           lines[row_index].strip())
                        if row:
                            wearers = wearers_for_label(row[1].strip())
                            pair = {wearers[0]: row[2].strip()} if wearers else {}
                        else:
                            pair = wardrobe_assignments(re.sub(r'^[-*]\s+', '', lines[row_index].strip()))
                        if not pair:
                            break
                        assignments.extend(pair.items())
                        consumed.add(row_index)
                if assignments:
                    quote = '\n'.join(lines[index:max(consumed) + 1])
                    for ident, value in assignments:
                        yield quote, f'{ident} {attribute}: {value}'
                    continue
                following = lines[index + 1]
                value = following.strip()
                if re.fullmatch(r'[\w][^:："“”!?。]{0,159}', value) and not re.match(
                        r'(?:씬|장면|scene|shot)\s*\d+', value, re.I):
                    consumed.add(index + 1)
                    yield original + '\n' + following, line + ' ' + value
                    continue
            wardrobe = _inline_wardrobe_evidence(line, humans)
            if wardrobe:
                for ident, clothing in wardrobe:
                    yield original, f'{ident} 의상: {clothing}'
            else:
                yield original, line

    for original, line in appearance_lines():
        field = re.fullmatch(r'(?:공통\s*)?([^:：]+)\s*[:：]\s*(.+)', line)
        if not field:
            field = re.fullmatch(r'(?:공통\s*)?([^:：]+?)(?:은|는)\s+(.+)', line)
        attribute = style_attribute(field[1]) if field else None
        named_field = _named_style_field(field[1], humans) if field and not attribute else None
        if named_field:
            attribute = named_field[1]
        scene_matches = cards_by_line.get(original.splitlines()[0].strip(), set())
        if len(scene_matches) > 1:
            continue
        card = next(iter(scene_matches), None)
        source_label = re.sub(r'^[-*]\s+', '', original.strip().replace('**', ''))
        common = source_label.startswith('공통')
        from_this_scene = bool(_WARDROBE_START_HERE.match(source_label))
        baseline_wardrobe = attribute == 'clothing' and bool(_WARDROBE_LABEL.match(source_label))
        if from_this_scene and card is None:
            notes.append({'sourceQuote': original.strip(), 'attribute': attribute,
                          'reason': 'source_appearance_scope_unresolved'})
            continue
        scope_card = card if from_this_scene or (card and not common and not baseline_wardrobe) else None
        if attribute:
            body = re.sub(r'(?:으로|로)\s*(?:해|설정해|바꿔)\s*(?:줘|주세요)[.!。]?$', '', field[2]).strip()
        else:
            # Recover literal wearing states and explicit changes only. Other
            # action clauses use the existing semantic design and evidence.
            prose = re.sub(r'^(?:행동(?: 및 상황)?|개요)\s*[:：]\s*', '', line)
            if re.search(r'["“”‘’]|않|말고|척|경우|대신|아니', prose):
                continue
            prose = re.sub(r'([을를로]\s*입고)(?=있|등장|앉아|서서|서\s*있)', r'\1 ', prose)
            state = re.match(
                r'^(?:(?P<actor>[\w-]+?)(?:에게|한테|은|는|이|가)\s+)?'
                r'(?P<value>[\w-]+?(?:[ \t]+[\w-]+?){0,5}?)(?:으로|을|를|로)\s*'
                r'(?P<verb>차려입은(?:\s+채)?|차려입고|입은(?:\s+채)?|입고(?=\s+(?:있|등장|앉아|서서|서\s*있))|착용한(?:\s+채)?|'
                r'(?:입혀|착용해|착용시켜)\s*(?:주세요|줘)|갈아입(?:는다|습니다|고))(?=\s|[.!。]|$)', prose)
            if not state:
                continue
            actor, value, verb = state.group('actor', 'value', 'verb')
            attribute = 'clothing'
            body = (actor + ': ' if actor else '') + value
            if not scene_matches and (verb.startswith('갈아입') or re.search(r'이후|잠시 후|나중에|\d+\s*초', prose)):
                continue
            if verb.startswith('갈아입'):
                scope_card = card
        receipt={'sourceQuote':original.strip(),'attribute':attribute}
        if re.search(r'\d+(?:\.\d+)?\s*초(?:부터|에|까지)?|(?:이후|나중에|잠시\s*후)\s', body):
            # The authored beat carries precise timing. Do not promote a timed
            # instruction to a global default or include its time in a garment name.
            notes.append({**receipt, 'reason': 'source_appearance_scope_unresolved'})
            continue
        if (re.search(r'["“”]|하지\s*(?:않|말)|착용하지|입지\s*않|경우|가정|예시|\b(?:not|if|example)\b',body,re.I)
                or not humans):
            notes.append({**receipt,'reason':'source_appearance_unresolved'});continue
        changing=bool(re.search(r'갈아입|바꿔\s*입|변경|\bchang(?:e|es|ing)\b',body,re.I))
        # Consume grammatical markers, not garment vocabulary. Keep the user's
        # garment description verbatim instead of translating or classifying it.
        body = re.sub(
            r'(?:을|를|으로|로)\s*(?:착용(?:한다|합니다)|입(?:는다|습니다|고\s*있(?:다|습니다))|'
            r'갈아입(?:는다|습니다))\s*[.!。]?$', '', body).strip()
        group=re.match(r'^(모든\s*(?:인물|사람|캐릭터)(?:은|는)?|(?:두|세|네|\d+)\s*사람\s*모두|남녀(?:\s*모두)?)\s+(.+)$',body)
        ids=[];value=None
        if group:
            target,value=group.groups();ids=[s['id'] for s in humans]
            count=re.match(r'(두|세|네|\d+)\s*사람',target)
            expected=(int(count[1]) if count[1].isdigit() else {'두':2,'세':3,'네':4}[count[1]]) if count else None
            if expected is not None and len(ids)!=expected:ids=[]
            if target.startswith('남녀'):
                males=[s for s in humans if 'male' in character_role_terms(s.get('label','')+' '+s['id'])]
                females=[s for s in humans if 'female' in character_role_terms(s.get('label','')+' '+s['id'])]
                ids=[s['id'] for s in males+females] if len(males)==len(females)==1 else []
        else:
            named=re.match(r'^(.+?)(?:은|는|이|가|[:：])\s+(.+)$',body)
            if named:
                target,value=named.groups()
                ids=wearers_for_label(target)
            elif len(humans)==1:ids=[humans[0]['id']];value=body
        if named_field:
            ids, value = [named_field[0]], body
        if not ids or not value or not value.strip():
            notes.append({**receipt,'reason':'source_appearance_unresolved'});continue
        rows=result.setdefault('appearanceDefaults',[]);scope=None
        changing = changing or scope_card is not None
        if changing:
            matches=([scope_card] if scope_card is not None else
                     [i for i,s in enumerate(sections) if original.strip() in s['text']])
            beats=result.get('beats',result.get('scenes',[]))
            candidates=[b for i,b in enumerate(beats) if len(matches)==1 and
                        b.get('sourceCard', b.get('card', b.get('sourceBeat', i))) == matches[0]]
            planned = [beat for beat in candidates if any(
                item.get('subject') in ids and source_quote_match(item.get('sourceQuote'), original)
                and any(style_attribute(attr.get('name')) == attribute for attr in item.get('attributes', []))
                for item in beat.get('appearanceChanges', []))]
            if not candidates or len(planned) > 1:
                notes.append({**receipt,'reason':'source_appearance_scope_unresolved'});continue
            rows=(planned or candidates)[0].setdefault('appearanceChanges',[]);scope=matches[0]
        for ident in ids:
            before=[deepcopy(r) for r in rows if r.get('subject')==ident]
            for row in rows:
                if row.get('subject')==ident:
                    row['attributes']=[a for a in row.get('attributes',[]) if style_attribute(a.get('name'))!=attribute]
            rows[:]=[r for r in rows if r.get('attributes')]
            rows.append({'subject':ident,'attributes':[{'name':attribute,'value':value}],
                         **({'sourceQuote':original.strip()} if changing else {})})
            if not changing:
                # A latest common declaration supersedes stale inferred scene
                # defaults. Explicit persistent changes are a separate layer.
                for scene in result.get('beats',result.get('scenes',[])):
                    for local in scene.get('appearanceDefaults',[]):
                        if local.get('subject')==ident:
                            previous=deepcopy(local.get('attributes',[]))
                            local['attributes']=[a for a in previous if style_attribute(a.get('name'))!=attribute]
                            if previous!=local['attributes']:
                                notes.append({**receipt,'reason':'source_appearance_supersedes_scene_default',
                                              'subject':ident,'before':previous,'value':value})
                    if 'appearanceDefaults' in scene:
                        scene['appearanceDefaults']=[r for r in scene['appearanceDefaults'] if r.get('attributes')]
                    if baseline_wardrobe and 'appearanceChanges' in scene:
                        for change in scene['appearanceChanges']:
                            if (change.get('subject') == ident
                                    and source_quote_match(change.get('sourceQuote'), original)):
                                change['attributes'] = [a for a in change['attributes']
                                                        if style_attribute(a.get('name')) != attribute]
                        scene['appearanceChanges'] = [r for r in scene['appearanceChanges'] if r['attributes']]
            notes.append({**receipt,'reason':'source_appearance_recovered','subject':ident,
                          'before':before,'value':value,'scope':'baseline' if scope is None else scope})
    # Scene-local AI defaults cannot restyle an existing character. Establish
    # any missing opening attributes once; use the persistent change channel
    # for later edits. Props retain their existing scene-specific semantics.
    human_ids = {subject['id'] for subject in humans}
    scenes = result.get('beats', result.get('scenes', []))
    for index, scene in enumerate(scenes):
        if index and 'appearanceDefaults' in scene:
            local_defaults = []
            for row in scene['appearanceDefaults']:
                ident = row['subject']
                if ident not in human_ids:
                    local_defaults.append(row)
                else:
                    notes.append({'reason': 'character_appearance_inherited', 'scene': index,
                                  'subject': ident, 'ignoredDefaults': deepcopy(row['attributes'])})
            scene['appearanceDefaults'] = local_defaults
        if change_sources is not None and 'appearanceChanges' in scene:
            sources = (request, *change_sources)
            accepted = []
            for change in scene['appearanceChanges']:
                if change['subject'] not in human_ids or any(
                        source_quote_match(change.get('sourceQuote'), source) for source in sources):
                    accepted.append(change)
                else:
                    notes.append({'reason': 'appearance_change_evidence_unconfirmed', 'scene': index,
                                  'subject': change['subject'], 'ignoredChange': deepcopy(change)})
            scene['appearanceChanges'] = accepted
    return result,notes


def authored_wardrobe_events(design, latest, original, output_duration):
    """Project explicit garment actions as windows, without inventing a change frame."""
    from ..scene.scene_intent import source_scene_sections
    from ..scene.scene_relations import object_reference_candidates

    humans = [s for s in design.get('subjects', []) if s.get('kind') == 'human']
    scenes = design.get('scenes', [])
    if not humans or not scenes:
        return []
    sources = {}
    for request in (original, latest):
        for source in source_scene_sections(request):
            ordinal = re.search(r'(?:씬|장면|scene|shot)\s*(\d+)', source['heading'], re.I)
            if ordinal:
                sources[int(ordinal[1])-1] = source
    scale = output_duration / scenes[-1]['end']
    events = []
    action = re.compile(
        r'(?P<actor>[^\s:：,.!?]+?)(?:은|는|이|가)\s+'
        r'(?P<garment>[^\s:：,.!?]+?)(?:을|를)\s+'
        r'(?P<operation>걸치|입고|입는|입는다|입으며|착용(?:하고|한다|하는)|벗고|벗는|벗는다|벗으며|벗어|탈의(?:하고|한다))')
    for index, source in sorted(sources.items()):
        matching = [scene for i, scene in enumerate(scenes) if scene.get('sourceCard', i) == index]
        if source['range'] and source['range'][1] <= scenes[-1]['end']:
            left, right = source['range']
        elif matching:
            left, right = matching[0]['start'], matching[-1]['end']
        else:
            continue
        text = '\n'.join(source['text'].splitlines()[1:])
        text = re.sub(r'“[^”]*”|"[^"]*"|‘[^’]*’', '', text)
        for match in action.finditer(text):
            # Negated, conditional or acting-as-if clauses need an explicit state.
            tail = text[match.end():].split('\n', 1)[0].split('.', 1)[0]
            if ((match['operation'] == '입고' and re.match(r'\s*(?:있|계시|등장|앉아|서서|서\s+있)', tail))
                    or re.search(r'않|말아|말고|않을|척|듯|하면|하려|시도', tail)):
                continue
            ids = object_reference_candidates(humans, match['actor'], kind='human')
            if not ids:
                name = re.sub(r'\s+', '', match['actor'])
                ids = {person['id'] for person in humans
                       if re.sub(r'\s+', '', person.get('label', '')) == name}
            if len(ids) != 1:
                continue
            events.append({'subject': next(iter(ids)), 'time': [round(left*scale,6), round(right*scale,6)],
                           'operation': 'remove' if match['operation'].startswith(('벗','탈의')) else 'put_on',
                           'garment': match['garment']})
    return events


def resolve_scene_appearance(design, objects, output_duration):
    """Resolve presentation defaults and explicit persistent changes by stable ID.

    This is intended appearance, never proof of actual rendered appearance.
    Empty strings mean unspecified; explicit text such as 'none' expresses removal.
    """
    subjects = {s['id'] for s in design.get('subjects', [])}
    scenes = design.get('scenes', [])
    if not scenes: return {'states': [], 'scenes': [], 'changes': []}
    duration = scenes[-1]['end']
    if (type(duration) not in (int,float) or not math.isfinite(duration) or duration<=0
            or type(output_duration) not in (int,float) or not math.isfinite(output_duration) or output_duration<=0):
        raise ValueError('외형 상태 시간 범위가 올바르지 않습니다.')
    def merge_rows(rows):
        merged = {}
        for row in rows:
            ident = row.get('subject')
            if ident not in subjects: raise ValueError('외형 정보가 알 수 없는 객체를 참조합니다.')
            target = merged.setdefault(ident, {})
            for attribute in row.get('attributes', []):
                name, value = attribute.get('name'), attribute.get('value')
                if not isinstance(name,str) or not name.strip() or not isinstance(value,str):
                    raise ValueError('외형 속성은 이름과 문자열 값이 필요합니다.')
                if not value.strip(): continue
                if name in target and target[name]!=value:
                    raise ValueError('같은 우선순위의 외형 속성이 충돌합니다: '+name)
                target[name] = value
        return merged
    base = {}
    for item in objects:
        if item.get('id') in subjects and item.get('appearance'):
            appearance = item['appearance']
            base[item['id']] = (deepcopy(appearance) if isinstance(appearance,dict)
                                else {'description':appearance})
    for ident, attributes in merge_rows(design.get('appearanceDefaults', [])).items():
        base.setdefault(ident, {}).update(attributes)
    result = {'states': [], 'scenes': [], 'changes': []}
    state_ids = {}; persistent = {}
    seconds = lambda time: round(time*output_duration/duration, 6)
    human_ids = {s['id'] for s in design.get('subjects', []) if s.get('kind') == 'human'}
    for index, scene in enumerate(scenes):
        rows = scene.get('appearanceDefaults', [])
        defaults = merge_rows([row for row in rows if not index or row['subject'] not in human_ids])
        if index == 0:
            for ident in human_ids & defaults.keys():
                base.setdefault(ident, {}).update(defaults[ident])
        changes = scene.get('appearanceChanges', [])
        merged_changes = merge_rows(changes)
        for change in changes:
            if not isinstance(change.get('sourceQuote'),str) or not change['sourceQuote'].strip():
                raise ValueError('외형 변경에는 원문 근거가 필요합니다.')
            result['changes'].append({'time':seconds(scene['start']), **deepcopy(change)})
        for ident, attributes in merged_changes.items():
            persistent.setdefault(ident, {}).update(attributes)
        assignments = []
        for ident in sorted(subjects):
            appearance = {**base.get(ident, {}), **defaults.get(ident, {}), **persistent.get(ident, {})}
            if not appearance: continue
            key = json.dumps([ident,appearance],ensure_ascii=False,sort_keys=True)
            if key not in state_ids:
                state_ids[key] = len(result['states'])+1
                result['states'].append({'id':state_ids[key], 'object':ident, 'appearance':appearance})
            assignments.append({'object':ident, 'state':state_ids[key]})
        result['scenes'].append({'time':[seconds(scene['start']),seconds(scene['end'])], 'objects':assignments})
    return result


def _appearance_description_projection(description, overridden):
    """Keep independently identifiable unaffected clauses, never rewrite source facts.

    This is a conservative projection of legacy prose, not semantic inference.
    Unknown/mixed clauses are omitted from delivery and remain in source records;
    a supplied identity reference carries details that cannot safely be separated.
    """
    patterns = {
        'clothing': r'\b(?:wear\w*|dress\w*|outfit\w*|cloth\w*|uniform\w*|attire|jacket\w*|blazer\w*|shirt\w*|pants|trousers|skirt\w*|shoe\w*|sneaker\w*|boot\w*|sock\w*|tie|ties|bow|accessor\w*|necklace\w*|earring\w*|belt\w*|coat\w*|hoodie\w*|hat\w*|cap|scarf|scarves|glove\w*)\b|의상|옷|교복|한복|입[은고]|착용|신발|치마|바지|재킷|목걸이|귀걸이',
        'hair': r'\b(?:hair\w*|bangs|ponytail\w*|braid\w*|bob|pixie|buzz\s*cut)\b|머리|헤어|단발|장발|숏컷',
        'face': r'\b(?:face|facial|eye\w*|nose|lip\w*|mouth|cheek\w*|chin|brow\w*|smil\w*|beard\w*|moustache\w*|mustache\w*)\b|얼굴|눈|코|입술|미소|수염',
        'body': r'\b(?:body|build|height|tall|short|slim|muscular|shoulder\w*|anatomy|proportion\w*)\b|체형|신장|신체|어깨',
        'age': r'\b(?:teen\w*|young(?:er)?|old(?:er)?|elderly|adult|child\w*|aged|years?[- ]old)\b|\d+\s*(?:세|살|대)',
        'color': r'\b(?:colo[ur]\w*|black|white|red|blue|green|brown|blond\w*|purple|pink|navy|grey|gray)\b|색|검[은정]|흰|갈색',
        'material': r'\b(?:material\w*|wood\w*|metal\w*|plastic|leather|fabric|cotton|silk)\b|재질|소재|금속|가죽',
        'style': r'\b(?:style|styled|vintage|streetwear|formal|casual|athleisure|fashion)\b|스타일|캐주얼|정장',
        'accessories': r'\b(?:accessor\w*|necklace\w*|earring\w*|jewel\w*|hat\w*|scarf|glasses|belt|watch)\b|액세서리|목걸이|귀걸이|모자|안경',
        'makeup': r'\b(?:makeup|make-up|lipstick|eyeliner|eyeshadow)\b|화장|메이크업|립스틱',
        'footwear': r'\b(?:shoes?|boots?|sneakers?|heels?|sandals?)\b|신발|운동화|구두',
        'texture': r'\b(?:texture\w*|smooth|rough|gloss\w*|matte|shiny)\b|질감|광택',
    }
    aliases = {'wardrobe':'clothing','outfit':'clothing','costume':'clothing',
               'hairstyle':'hair','eyes':'face','skin':'face','facial_features':'face',
               'anatomy':'body','height':'body','build':'body','colour':'color'}
    scopes = {aliases.get(name.casefold(), name.casefold()) for name in overridden}
    # A new arbitrary attribute cannot safely be located in unstructured prose.
    unknown_scope = bool(scopes - patterns.keys())
    kept=[]; omitted=[]
    # Split only at sentence boundaries or an explicit new attribute clause.
    # Internal commas (white piping, a shirt, a tie) stay with their clothing clause.
    clauses=re.split(r'(?<=[.!?。])\s+|;\s*|,\s*(?=(?:(?:and|with)\s+)?(?:wear\w*|dress\w*|hair\b|eyes\b|face\b))'
                     r'|\s+and\s+(?=(?:(?:she|he|they|it)\s+)?(?:(?:is|are)\s+)?(?:wear\w*|dress\w*|has\b|have\b))',
                     description, flags=re.I)
    age_prefix=r'\b(?:teenage|teenaged|young(?:er)?|elderly|adult|old(?:er)?|childlike|\d+[- ]year[- ]old)\s+|\d+\s*(?:세|살|대)\s*'
    for clause in clauses:
        candidate=clause.strip()
        if 'age' in scopes:
            candidate=re.sub(age_prefix,'',candidate,flags=re.I).strip()
        kinds={name for name,pattern in patterns.items() if re.search(pattern,candidate,re.I)}
        # Colour or material alone does not identify what is being described.
        # A legacy clause such as "Cream knitwear" cannot override a new outfit.
        ambiguous_style = bool(scopes & {'clothing', 'footwear', 'accessories', 'makeup'}
                               and kinds <= {'color', 'material', 'style', 'texture'})
        if unknown_scope or not kinds or kinds & scopes or ambiguous_style:
            omitted.append(clause)
        elif candidate:
            kept.append(candidate)
    return ' '.join(clause if clause.endswith(('.', '!', '?', '。')) else clause+'.' for clause in kept), {
        'overriddenAttributes':sorted(overridden),
        'retainedClauseCount':len(kept),'omittedClauseCount':len(omitted),
        'method':'conservative_source_clause_projection',
        'unseparatedDetails':'identity_reference' if omitted else 'none'}


STYLE_ATTRIBUTE_NAMES = {
    'clothing': 'clothing', 'wardrobe': 'clothing', 'outfit': 'clothing',
    'costume': 'clothing', 'apparel': 'clothing', 'attire': 'clothing',
    'hair': 'hair', 'hairstyle': 'hair', 'hair_style': 'hair',
    '의상': 'clothing', '복장': 'clothing', '옷': 'clothing', '옷차림': 'clothing',
    '옷_차림': 'clothing', '의복': 'clothing', '착장': 'clothing', '코스튬': 'clothing',
    '헤어': 'hair', '헤어스타일': 'hair',
    '머리스타일': 'hair', '머리_스타일': 'hair', '헤어_스타일': 'hair',
    'footwear': 'footwear', 'shoes': 'footwear', '신발': 'footwear',
    'accessories': 'accessories', 'accessory': 'accessories', '액세서리': 'accessories', '악세사리': 'accessories',
    'makeup': 'makeup', 'make_up': 'makeup', '화장': 'makeup', '메이크업': 'makeup',
}


def style_attribute(name):
    if not isinstance(name, str):
        return None
    key = re.sub(r'[ -]+', '_', name.strip().lower())
    return STYLE_ATTRIBUTE_NAMES.get(key)


def project_cast_appearance(design, objects, output_duration, *, identity_references, asset_objects=(),
                            profile_wardrobe=()):
    """Project delivery copies; source descriptions and execution stay untouched.

    Resolve explicit per-state attributes before delivery. Preserve the original
    baseline internally, but omit superseded wardrobe and hair from delivery.
    """
    rows = deepcopy(objects)
    asset_objects = {row['id'] for row in design.get('subjects', [])
                     if row.get('kind') == 'human' and row['id'] in asset_objects}
    human_ids = {s['id'] for s in design.get('subjects', []) if s.get('kind') == 'human'}
    if asset_objects:
        design = deepcopy(design)
        for owner in (design, *design.get('scenes', [])):
            for field in ('appearanceDefaults', 'appearanceChanges'):
                if field in owner:
                    canonical = {(row.get('subject'), attr.get('name')) for row in owner[field]
                                 for attr in row.get('attributes', [])
                                 if style_attribute(attr.get('name')) == attr.get('name')
                                 and str(attr.get('value') or '').strip()}
                    projected = []
                    for row in owner[field]:
                        if row.get('subject') not in asset_objects:
                            projected.append(row)
                            continue
                        attributes = []
                        for attr in row.get('attributes', []):
                            name = style_attribute(attr.get('name'))
                            if name and (name == attr.get('name') or (row['subject'], name) not in canonical):
                                attributes.append({**attr, 'name': name})
                        if attributes:
                            projected.append({**row, 'attributes': attributes})
                    owner[field] = projected
    timeline = resolve_scene_appearance(design, objects, output_duration)
    explicit = {}; defaults = {}
    groups = [design.get('appearanceDefaults', [])]
    for scene in design.get('scenes', []):
        groups.extend(scene.get(key, []) for key in ('appearanceDefaults', 'appearanceChanges'))
    for group in groups:
        for row in group:
            for attr in row.get('attributes', []):
                if isinstance(attr.get('value'), str) and attr['value'].strip():
                    explicit.setdefault(row['subject'], set()).add(attr['name'])
    for row in design.get('appearanceDefaults', []):
        defaults.setdefault(row['subject'],set()).update(attr['name'] for attr in row.get('attributes',[])
            if isinstance(attr.get('value'),str) and attr['value'].strip())
    active = {ident:set(names) for ident,names in defaults.items()}
    state_overrides = {}
    for index, (scene, assignment) in enumerate(zip(design.get('scenes', []), timeline['scenes'])):
        local = {}
        for field in ('appearanceDefaults','appearanceChanges'):
            for item in scene.get(field,[]):
                names={a['name'] for a in item.get('attributes',[]) if isinstance(a.get('value'),str) and a['value'].strip()}
                local.setdefault(item['subject'],set()).update(names)
                if field == 'appearanceChanges' or (index == 0 and item['subject'] in human_ids):
                    active.setdefault(item['subject'], set()).update(names)
        for entry in assignment['objects']:
            names=active.get(entry['object'],set()) | local.get(entry['object'],set())
            state_overrides.setdefault(entry['state'],set()).update(names)
    for state in timeline['states']:
        if state['object'] in asset_objects:
            profile_clothing = state['object'] in profile_wardrobe and state['appearance'].get('clothing')
            state['appearanceAuthority'] = ('asset_identity_prompt_style'
                                            if profile_clothing or state_overrides.get(state['id'])
                                            else 'registered_asset')
    notes = []
    for row in rows:
        ident = row.get('id')
        if ident not in explicit:
            continue
        states = [state for state in timeline['states'] if state['object'] == ident]
        if not states:
            continue
        source = row.get('appearance')
        description = source if isinstance(source, str) else (source or {}).get('description')
        reference = identity_references.get(ident)
        missing_reference = bool(description and not reference)
        projections=[]
        for state in states:
            appearance = state['appearance']
            overridden=state_overrides.get(state['id'],set())
            appearance.pop('descriptionExcludes',None)
            if ident in asset_objects:
                for key in list(appearance):
                    canonical = style_attribute(key)
                    if canonical in overridden and key != canonical:
                        appearance.pop(key)
            if description and appearance.get('description') == description and overridden:
                clean, diagnostic=_appearance_description_projection(description,overridden)
                if clean:appearance['description']=clean
                else:appearance.pop('description',None)
                if diagnostic['omittedClauseCount'] and not reference:
                    diagnostic['unseparatedDetails']='unverified_no_identity_reference'
                projections.append({'state':state['id'],**diagnostic})
            if reference:
                appearance['identityReference'] = reference
        # Only the opening state belongs in CAST. Later changes stay in the timeline.
        first = next((entry for entry in timeline['scenes'][0]['objects'] if entry['object'] == ident), None)
        if first:
            row['appearance'] = deepcopy(next(state['appearance'] for state in states if state['id'] == first['state']))
        notes.append({'object': ident, 'status': 'unresolved' if missing_reference else 'resolved',
                      **({'reason':'appearance_identity_reference_unavailable'} if missing_reference else {}),
                      'attributes': sorted(explicit[ident]),
                      'identityReference': reference, 'mixedSourceDescriptionReplaced': bool(projections),
                      'sourceDescriptionPreserved':bool(description),
                      'descriptionProjection':projections})
    return rows, timeline, notes


def previs_character_cast(assets, subjects, request, *, auto_assign=True, exact_only=False):
    """Assign registered images to scene roles using the existing casting rules."""
    from .asset_object_bindings import resolve_character_links, character_role_terms
    actors = []
    for asset in assets:
        label = asset.get('label') or ''
        description = asset.get('appearance') or ''
        actors.append({
            'character_id': asset['id'], 'label': label, 'identity_description': description,
            'aliases': list(asset.get('aliases') or ()),
            'source_object_ids': [asset['sourceObjectId']] if asset.get('sourceObjectId') else [],
            'appearance_authority': 'registered_asset', 'casting_kind': 'human',
            'casting_roles': sorted(character_role_terms(label + ' ' + str(description))),
        })
    linked, report = resolve_character_links(actors, subjects, request=request,
                                             auto_assign=auto_assign, exact_only=exact_only)
    return [{'assetId': actor['character_id'], 'objectId': actor['source_object_ids'][0]}
            for actor in linked if len(actor['source_object_ids']) == 1], report


def previs_asset_appearance(design, request, bindings):
    subjects = {binding['objectId'] for binding in bindings}
    if not subjects:
        return design
    result, _ = recover_authored_appearance(design, request, asset_objects=subjects)
    for owner in (result, *result.get('scenes', [])):
        for key in ('appearanceDefaults', 'appearanceChanges'):
            if key not in owner:
                continue
            for row in owner[key]:
                if row['subject'] in subjects:
                    row['attributes'] = [attribute for attribute in row['attributes']
                                         if style_attribute(attribute['name'])]
            owner[key] = [row for row in owner[key] if row['attributes']]
    return result


def character_records(assets, bundle=None, *, parts=None):
    """Derive stable IDs from registered assets and named sheet panels."""
    parts = (bundle or {}).get("assetParts") or parts or [
        {"sourceIndex": index} for index in range(1, len(assets) + 1)
    ]
    entities = (bundle or {}).get("mapping", {}).get("entities")
    if entities is None:
        entities = [{"id": "asset-" + str(index), "assetIndices": [index],
                     "label": part.get("label") or assets[part["sourceIndex"] - 1].get("name", "Character"),
                     "appearance": "Use the referenced character asset.", "frames": [],
                     "sourceObjectIds": [object_id] if (object_id := assets[part["sourceIndex"] - 1].get('sourceObjectId')) else []}
                    for index, part in enumerate(parts, 1)]
    # Fixed links take precedence over a guide's interpretation of these images.
    fixed_parts = {}
    for index, part in enumerate(parts, 1):
        asset = assets[part['sourceIndex'] - 1]
        if asset['role'] != 'character':
            continue
        targets = asset.get('sourceObjectIds') or ([asset['sourceObjectId']] if asset.get('sourceObjectId') else [])
        if not targets:
            continue
        # A guide can identify individual sheet members; do not bind all panels to a whole-sheet target.
        if 'bbox' not in part and (len(targets) > 1 or asset.get('confirmedSceneBinding')):
            existing = [entity for entity in entities if index in entity['assetIndices']]
            if len(targets) > 1 or len(existing) != 1 or existing[0].get('sourceObjectIds') != targets:
                fixed_parts[index] = targets
    if fixed_parts:
        entities = [{**entity, 'assetIndices': [index for index in entity['assetIndices'] if index not in fixed_parts]}
                    for entity in entities]
        entities.extend({'id': f'asset-{index}', 'assetIndices': [index], 'sourceObjectIds': [target],
                         'label': assets[parts[index - 1]['sourceIndex'] - 1].get('label') or target,
                         'appearance': 'Use the registered character asset.', 'frames': [],
                         'sharedAssetInstance': target if len(targets) > 1 else None}
                        for index, targets in fixed_parts.items() for target in targets)
    records = {}
    for entity in entities:
        references = []
        identity = []
        declared_labels=[]
        for index in entity["assetIndices"]:
            part = parts[index - 1]
            asset = assets[part["sourceIndex"] - 1]
            if asset["role"] != "character":
                continue
            declared_labels.extend(v for v in (asset.get('label'),part.get('label')) if isinstance(v,str) and v.strip())
            panel = part.get("label", "").strip().casefold() if "bbox" in part else ""
            panel_key = panel or part.get("bbox", "whole")
            identity.append({"asset_id": asset["id"], "panel": panel_key})
            references.append({"asset_id": asset["id"], "image_index": part["sourceIndex"],
                               **({'source_name': str(asset['name']).replace('\\', '/').rsplit('/', 1)[-1]}
                                  if asset.get('name') and 'bbox' not in part else {}),
                               **{key: part[key] for key in ("label", "bbox") if key in part}})
        if not identity:
            continue
        key = json.dumps(sorted(identity, key=lambda item: json.dumps(item, sort_keys=True)), sort_keys=True)
        if instance := entity.get('sharedAssetInstance'):
            key = json.dumps({'assets': json.loads(key), 'objectId': instance}, sort_keys=True)
        identifier = uuid5(NAMESPACE_URL, "previs-character:" + key).hex
        character_id = "char_" + identifier
        if character_id in records:
            records[character_id]["aliases"]=list(dict.fromkeys(records[character_id]["aliases"]+[entity['id'],*declared_labels]))
            continue
        records[character_id] = {
            "character_id": character_id, "identity_key": key,
            **default_voice_profile(identifier),
            "label": entity["label"], "appearance": entity["appearance"],
            "asset_refs": references, "aliases": list(dict.fromkeys([entity['id'],*declared_labels])),
            "source_object_ids": entity.get("executionObjectIds") or entity.get("sourceObjectIds", []),
            "layout_samples": entity.get("frames", []),
            **({'analysis_confidence':entity['confidence']} if 'confidence' in entity else {}),
        }
    for record in records.values():
        sources=[];descriptions=[]
        for ref in record['asset_refs']:
            asset=assets[ref['image_index']-1]
            # A split sheet may describe multiple people; whole-sheet ages are not member evidence.
            fields=(('part_label',ref.get('label')), ) if ref.get('bbox') else (
                ('asset_label',asset.get('label')),('asset_description',asset.get('appearance')))
            for field,value in fields:
                if isinstance(value,str):
                    sources.append({'assetId':asset['id'],'source':field,'value':value})
                    descriptions.append(value)
        if descriptions:
            record['identity_description']='\n'.join(dict.fromkeys(descriptions))
        age=declared_voice_age(sources)
        if age:
            record['voice_age']=age
    return list(records.values())


def match_wardrobe_references(timeline, assets, *, subjects, bindings=(), cast_by_asset=None,
                              appearance_recovery=(), previs_samples=(), job_id=None, stage='guide',
                              resolved_bindings=None):
    """Link garment images to matching stable clothing states and supported wearers."""
    from .asset_object_bindings import character_role_terms, registered_character_gender

    people = {row['id']: row for row in subjects if row.get('kind') == 'human'}
    if resolved_bindings is not None:
        wearers_by_asset = {}
        for row in resolved_bindings:
            if row.get('objectId') in people and row.get('assetId'):
                wearers_by_asset.setdefault(row['assetId'], []).append(row['objectId'])
        return {index: tuple(dict.fromkeys(wearers_by_asset[asset['id']]))
                for index, asset in enumerate(assets, 1) if asset.get('id') in wearers_by_asset}
    roles_by_person = {ident: character_role_terms(ident + ' ' + str(row.get('label') or ''))
                       for ident, row in people.items()}
    cast_objects = dict(cast_by_asset or {})
    cast_objects.update((row['assetId'], row['objectId']) for row in bindings if row.get('purpose') == 'cast')
    genders = {}
    for asset in assets:
        ident = cast_objects.get(asset.get('id'))
        gender = registered_character_gender(asset) if ident in people else None
        if gender:
            genders.setdefault(ident, set()).add(gender)
    for ident, values in genders.items():
        if len(values) == 1 and not roles_by_person[ident].intersection({'male', 'female'}):
            roles_by_person[ident].update(values)
    assigned_assets = {row.get('assetId') for row in bindings}
    confirmed_wearers = {}
    for row in bindings:
        if row.get('purpose') in ('wear', 'wardrobe') and row.get('objectId') in people:
            confirmed_wearers.setdefault(row.get('assetId'), []).append(row['objectId'])
    garments = {}
    for state in timeline['states']:
        if state['object'] in people:
            clothing = state['appearance'].get('clothing')
            if isinstance(clothing, str) and clothing.strip():
                garments.setdefault(state['object'], set()).add(clothing)
    confirmed = {row['subject'] for row in appearance_recovery
                 if row.get('reason') == 'source_appearance_recovered' and row.get('attribute') == 'clothing'}
    # MP4 measurements associate visible people with execution IDs. The
    # authored clothing state supplies the garment, not the proxy pixels.
    confirmed.update(row['id'] for sample in previs_samples for row in sample.get('subjects', ())
                     if row.get('projectionPresence') == 'in_frame' and row.get('bbox'))
    candidates = {}
    unknown_role_matches = set()
    matches = {}
    compared_assets = {}
    role_mismatches = {}
    for index, asset in enumerate(assets, 1):
        if asset.get('role') != 'object':
            continue
        names = {Path(str(asset.get(key) or '')).stem.strip() for key in ('name', 'label')}
        already_bound = (asset.get('id') in assigned_assets or bool(asset.get('sourceObjectId'))
                         or bool(asset.get('sourceObjectIds')))
        if job_id is not None:
            compared_assets[index] = (sorted(name[:100] for name in names if name), already_bound)
        if wearers := confirmed_wearers.get(asset.get('id')):
            matches[index] = tuple(dict.fromkeys(wearers))
            continue
        if (asset.get('purpose') == 'wear' and asset.get('sourceObjectId') in people):
            matches[index] = (asset['sourceObjectId'],)
            continue
        if already_bound:
            continue
        for ident, values in garments.items():
            if len(values) != 1 and ident not in confirmed:
                continue
            roles = roles_by_person[ident]
            for title, qualifiers in _wardrobe_asset_names(asset):
                matched_values = {value for value in values if _wardrobe_name_matches(title, value, qualifiers)}
                missing_roles = qualifiers - roles
                unknown_gender = bool(missing_roles) and missing_roles <= {'male', 'female'} and not (
                    roles & {'male', 'female'})
                if matched_values and (not missing_roles or unknown_gender):
                    candidates.setdefault(index, {}).setdefault(ident, set()).add(title.casefold())
                    if unknown_gender:
                        unknown_role_matches.add((index, ident))
                elif matched_values and job_id is not None:
                    role_mismatches.setdefault(index, set()).add(ident)
    asset_counts = {}
    for owners in candidates.values():
        for ident, values in owners.items():
            for value in values:
                key = (ident, value)
                asset_counts[key] = asset_counts.get(key, 0) + 1
    for index, owners in candidates.items():
        wearers = tuple(ident for ident, values in owners.items() if (len(owners) == 1 or ident in confirmed)
                        and (len(owners) == 1 or (index, ident) not in unknown_role_matches)
                        and all(asset_counts[ident, value] == 1 for value in values))
        if wearers:
            matches[index] = wearers
    stable_clothing = {ident for ident, values in garments.items()
                       if len(values) == 1 and any(isinstance(value, str) and value.strip() for value in values)}
    has_clothing = any(isinstance(value, str) and value.strip()
                       for values in garments.values() for value in values)
    recovered = set()
    if len(people) == 1 and not has_clothing and not matches:
        ident = next(iter(people))
        outfits = unassigned_wardrobe_indices(assets, {}, bindings=bindings)
        if len(outfits) == 1 and not any(row.get('purpose') in ('wear', 'wardrobe') for row in bindings):
            index = next(iter(outfits))
            asset = assets[index - 1]
            qualifiers = set().union(*(terms for _, terms in _wardrobe_asset_names(asset)))
            if (asset.get('id') not in assigned_assets and qualifiers <= roles_by_person[ident]
                    and asset.get('purpose') in (None, '', 'wear', 'wardrobe', 'clothing', 'costume')):
                matches[index] = (ident,)
                recovered.add(index)
    descriptions = {
        'single_pair': '단일 인물과 선택 의상 연결',
        'matched': '착용 대상 확정',
        'existing_binding': '기존 객체 연결이 있어 자동 착용 매칭 제외',
        'no_asset_name': '비교할 에셋 이름 또는 라벨 없음',
        'no_stable_clothing': ('구간별 의상이 다르거나 일부 미확정' if has_clothing else '장면 의상 정보 없음'),
        'multiple_wearers_without_evidence': '복수 착용 후보를 확정할 근거 부족',
        'competing_garment_assets': '동일 착용자에 복수 의상 에셋이 매칭됨',
        'role_mismatch': '의상 이름은 일치하나 에셋의 인물 조건이 다름',
        'no_clothing_match': '에셋 이름·라벨이 확정 의상 설명과 일치하지 않음',
    }
    stage_label = {'guide': '공간 가이드', 'event_delivery': '영상 전달'}.get(stage, stage)
    for index, (names, already_bound) in compared_assets.items():
        asset = assets[index - 1]
        owners = candidates.get(index, [])
        if index in matches:
            reason = 'single_pair' if index in recovered else 'matched'
        elif already_bound:
            reason = 'existing_binding'
        elif not names:
            reason = 'no_asset_name'
        elif not stable_clothing:
            reason = 'no_stable_clothing'
        elif owners:
            reason = 'multiple_wearers_without_evidence' if len(owners) > 1 and not confirmed.intersection(owners) else 'competing_garment_assets'
        elif index in role_mismatches:
            reason = 'role_mismatch'
        else:
            reason = 'no_clothing_match'
        asset_label = ' '.join(str(asset.get('label') or '').split())[:100]
        if not asset_label:
            asset_label = ' '.join((names[0] if names else '이름 없음').split())
        result = descriptions[reason]
        if index in matches:
            result += ' · ' + ', '.join(matches[index])
        logging.getLogger('uvicorn.error').info(
            '[wardrobe-link] 작업 %s · %s\n  에셋 %d번 %s (%s)\n  %s',
            job_id, stage_label, index, asset_label, asset.get('id'), result,
        )
    return matches


def wardrobe_binding_rows(assets, matches):
    return [{'assetIndex': index, 'assetId': assets[index - 1]['id'],
             'objectId': wearer, 'purpose': 'wear'}
            for index, wearers in matches.items() for wearer in wearers if assets[index - 1].get('id')]


def apply_bound_wardrobe_defaults(design, authored, wardrobe, *, latest='', original='', assets=()):
    """Let a confirmed outfit own baseline clothing without rewriting source data."""
    wearers = {ident for owners in wardrobe.values() for ident in owners}
    if not wearers:
        return design, {}
    timed = {row['subject'] for row in authored_wardrobe_events(
        design, latest, original, design['scenes'][-1]['end']) if row['subject'] in wearers}
    timing = re.compile(
        r'\d+(?:\.\d+)?\s*(?:초|s(?:ec(?:onds?)?)?)\s*(?:부터|이후|까지|[~–—-])'
        r'|(?:씬|장면)\s*\d+\s*(?:부터|에서부터|이후|까지)'
        r'|갈아입|갈아\s*입|벗(?:고|어|는|는다)|탈의'
        r'|\b(?:from|after|until|at)\s+(?:(?:scene|shot)\s+\d+|\d+(?:\.\d+)?\s*(?:s|seconds?)\b)'
        r'|\b(?:put(?:s|ting)? on|take(?:s)? off|chang(?:e|es|ing) into)\b', re.I)
    from ..scene.scene_intent import source_quote_match, source_scene_sections
    later_scenes = [scene['text'] for source in (latest, original)
                    for scene in source_scene_sections(source)[1:]]
    humans = [subject for subject in design.get('subjects', []) if subject.get('kind') == 'human']
    for row in authored['changes']:
        quote = row.get('sourceQuote') or ''
        field = re.match(r'^\s*(?:[-*]\s+)?([^:\r\n：]+)[:：]', quote.replace('**', ''))
        scoped_field = ((field and (style_attribute(field[1]) or _named_style_field(field[1], humans)))
                        or _PARENTHETICAL_WARDROBE.fullmatch(re.sub(r'^[-*]\s+', '', quote.strip().replace('**', ''))))
        explicit_scope = _WARDROBE_START_HERE.match(re.sub(r'^[-*]\s+', '', quote.strip().replace('**', '')))
        if (row['subject'] in wearers and (explicit_scope or timing.search(quote) or scoped_field and any(
                source_quote_match(quote, scene) for scene in later_scenes))
                and any(style_attribute(a.get('name')) == 'clothing' for a in row['attributes'])):
            timed.add(row['subject'])
    values = {}
    for row in authored['states']:
        if row['object'] in wearers and (clothing := row['appearance'].get('clothing')):
            values.setdefault(row['object'], set()).add(clothing)
    defaults = {ident: next(iter(garments)) for ident, garments in values.items()
                if ident not in timed and len(garments) == 1}
    asset_clothing = {}
    for index, owners in wardrobe.items():
        if not 1 <= index <= len(assets):
            continue
        asset = assets[index - 1]
        names = _wardrobe_asset_names(asset)
        description = asset.get('appearance')
        clothing = description.strip() if isinstance(description, str) and description.strip() else (
            names[0][0] if names else '')
        for ident in owners:
            if clothing and ident not in values and ident not in timed:
                asset_clothing.setdefault(ident, []).append(clothing)
    defaults.update({ident: ', '.join(dict.fromkeys(items)) for ident, items in asset_clothing.items()})
    if not defaults:
        return design, defaults

    resolved = deepcopy(design)
    for owner in (resolved, *resolved['scenes']):
        for field in ('appearanceDefaults', 'appearanceChanges'):
            if field not in owner:
                continue
            for row in owner[field]:
                if row['subject'] in defaults:
                    row['attributes'] = [a for a in row['attributes'] if style_attribute(a['name']) != 'clothing']
            owner[field] = [row for row in owner[field] if row['attributes']]
    resolved.setdefault('appearanceDefaults', []).extend(
        {'subject': ident, 'attributes': [{'name': 'clothing', 'value': clothing}]}
        for ident, clothing in defaults.items())
    return resolved, defaults


def wardrobe_reference_line(index, wearers, *, full_sequence=None, asset=None):
    if full_sequence is None or all(wearer in full_sequence for wearer in wearers):
        when = "throughout"
    else:
        when = "according to their resolved wardrobe timeline"
    names = _wardrobe_asset_names(asset) if asset else []
    line = f"Image {index}: clothing worn by {', '.join(wearers)} {when}; do not stage it separately."
    if when == 'throughout':
        line += " It defines clothing over any outfit shown in the character identity references."
    if names and when != 'throughout':
        line += f" Apply this image only where the timeline calls for {names[0][0]}."
    return line


_WARDROBE_FILENAME_PREFIX = '의상_'


def unassigned_wardrobe_indices(assets, matched, *, bindings=()):
    """Exclude recognizable clothing only when no wearer or registered prop owns it."""
    from .asset_roles import canonical_asset_role
    bound = {row.get('assetId') for row in bindings if row.get('objectId')}
    garment = re.compile(
        r'(?:복장|의상|코스튬|유니폼|후드(?:\s*(?:집업|티|패션))?|재킷|셔츠|치마|바지|한복|운동복|교복|정장|수영복|잠옷|[가-힣]{2,}복)'
        r'(?=$|[\s_-]|남성|여성|남자|여자)|'
        r'\b(?:outfit|costume|wardrobe|uniform|hoodie|jacket|shirt|dress|skirt|trousers|coat)\b', re.I)
    excluded = set()
    for index, asset in enumerate(assets, 1):
        if (canonical_asset_role(asset.get('role')) != 'object' or index in matched
                or asset.get('id') in bound or asset.get('sourceObjectId') or asset.get('sourceObjectIds')):
            continue
        tags = (asset.get(key) for key in ('purpose', 'referenceUse', 'category'))
        names = [Path(str(asset.get(key) or '')).stem.strip() for key in ('name', 'label')]
        if any(tag in ('wear', 'wardrobe', 'clothing', 'costume') for tag in tags) or any(
                name.startswith(_WARDROBE_FILENAME_PREFIX) or garment.search(re.sub(r'[_-]', ' ', name))
                for name in names):
            excluded.add(index)
    return excluded


def _wardrobe_comparison_name(value):
    value = re.sub(r'\s+(?:옷|의상|코스튬)$', '', value.strip())
    return re.sub(r'\s*복\s*장$', '복', value)


def _wardrobe_role_name(value):
    from .asset_object_bindings import character_role_terms

    # Short gender prefixes apply to apparel names, such as 여세미정장.
    value = re.sub(r'^([남여])(?=[ _-]|(?:세미\s*)?정장|한복|교복|후드|셔츠|재킷|운동복|수영복)',
                   lambda match: '남성' if match[1] == '남' else '여성', value)
    match = re.fullmatch(r'(?:(여성|남성|여자|남자)[ _-]*)?(.+?)(?:[ _-]*(여성|남성|여자|남자))?', value)
    if not match:
        return '', set()
    left, title, right = match.groups()
    return _wardrobe_comparison_name(title), character_role_terms(' '.join(filter(None, (left, right))))


def _wardrobe_asset_names(asset):
    result = []
    for key in ('label', 'name'):
        name = Path(str(asset.get(key) or '')).stem.strip().removeprefix(_WARDROBE_FILENAME_PREFIX)
        if name:
            result.append(_wardrobe_role_name(name))
    return result


def _wardrobe_name_matches(title, clothing, qualifiers):
    if not title or not clothing:
        return False
    # Keep the authored description for rendering, but allow trailing visual notes.
    pattern = (r'(?<![\w])' + re.escape(title) +
               r'(?:\s*옷)?(?=$|\s*[,·+&/]|(?:과|와|에)\s|\s+(?:and|with|위에|아래에|그리고|및)\s)')
    plain = re.sub(r'(?:\s*\([^()]+\))+\s*$', '', clothing)
    for value in (clothing, plain):
        normalized, roles = _wardrobe_role_name(value)
        if qualifiers and roles and qualifiers.isdisjoint(roles):
            continue
        if re.search(pattern, normalized, re.I):
            return True
    return False


def guide_appearance_at(frame, *, timeline, mapping, object_links, design):
    time = frame['time']
    selected = [s for s in timeline['scenes'] if s['time'][0] <= time < s['time'][1]]
    if not selected and timeline['scenes'] and time == timeline['scenes'][-1]['time'][1]:
        selected = timeline['scenes'][-1:]
    subjects = {s['id']: s for s in design.get('subjects', [])}
    assignments = {row['object']: row['state'] for row in selected[0]['objects']} if len(selected) == 1 else {}
    states = {(row['object'], row['id']): row['appearance'] for row in timeline['states']}
    result = {}
    for entity in mapping['entities']:
        roots = entity.get('executionObjectIds') or [object_links.get(i, i) for i in entity.get('sourceObjectIds', [])]
        if not roots and entity['id'] in subjects:
            roots = [entity['id']]
        roots = list(dict.fromkeys(roots))
        if len(roots) != 1:
            continue
        ident = roots[0]
        registered = (entity.get('appearanceAuthority') == 'registered_asset'
                      and subjects.get(ident, {}).get('kind') == 'human')
        authored = states.get((ident, assignments.get(ident)))
        appearance = entity.get('appearance')
        if registered:
            appearance = appearance or 'Use the assigned character image as the identity reference.'
            authored = {key: value for key, value in (authored or {}).items() if style_attribute(key)}
            if not authored:
                result[entity['id']] = {'objectId': ident, 'attributes':
                    deepcopy(appearance) if isinstance(appearance, dict) else {'description': appearance}}
                continue
        if authored is not None:
            attributes = deepcopy(authored)
            if attributes and appearance:
                # Resolve only this instant's confirmed overrides over the asset defaults.
                # Later changes remain in the original timeline and cannot leak backwards.
                current = {'subjects': [{'id': ident, 'kind': subjects.get(ident, {}).get('kind')}],
                    'appearanceDefaults': [{'subject': roots[0], 'attributes': [
                        {'name': name, 'value': value} for name, value in attributes.items()]}],
                    'scenes': [{'start': 0, 'end': 1}]}
                _, projected, _ = project_cast_appearance(current,
                    [{'id': roots[0], 'appearance': appearance}], 1,
                    identity_references={ident: 'assigned original asset image'},
                    asset_objects={ident} if registered else ())
                attributes = deepcopy(projected['states'][0]['appearance'])
                attributes.pop('identityReference', None)  # Image numbers already carry this link.
            result[entity['id']] = {'objectId': roots[0], 'attributes': attributes}
    return result
