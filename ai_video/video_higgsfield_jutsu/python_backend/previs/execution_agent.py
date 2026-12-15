"""Source-backed execution review and bounded corrections before compilation."""
import json
import re
import time
from copy import deepcopy

import httpx

from ..scenario.sessions import deduplicate_scenario_echo


_REVIEW_FIELDS = re.compile(
    r'(?:subjects\[\d+\]\.(?:size|position)|'
    r'beats\[\d+\]\.actions\[\d+\]\.(?:action|position|target|interactionTarget|releaseTarget|hand|ownership)|'
    r'relations\[\d+\]\.(?:target|kind|scope)|initialOwnership\[\d+\]\.(?:owner|hand|prop))'
)
_REVIEW_ACTION_FIELD = re.compile(r'(beats\[(\d+)\]\.actions\[(\d+)\])\.action')


def _feasible_action_replacements(item, direction, repair_findings, subjects):
    from ..scene_contract import PAIR_ACTIONS, PROP_ACTIONS, action_channel
    from ..resources.scene_interaction import _OPERATION_KINDS
    from ..resources.scene_props import scene_prop_key

    match = _REVIEW_ACTION_FIELD.fullmatch(item['path'])
    row = direction['beats'][int(match[2])]['actions'][int(match[3])]
    current = row.get('action')
    channel = action_channel(current, row.get('bodyPart'))
    evidence = item['context']['source']
    linked = {
        requirement['value'] for requirement in direction.get('requirements') or []
        if requirement.get('kind') == 'action' and isinstance(requirement.get('value'), str)
        and isinstance(quote := requirement.get('sourceQuote'), str) and quote.strip()
        and (quote in evidence or evidence in quote)
        and int(match[2]) in (requirement.get('beats') or [])
        and row.get('subject') in (requirement.get('subjects') or [])
    }
    target_path = f'{match[1]}.target'
    coupled = (target_path in repair_findings and
               repair_findings[target_path]['sourceQuote'] == repair_findings[item['path']]['sourceQuote'])
    targets = list(subjects.values()) if coupled else [subjects.get(row.get('target'), {})]
    if coupled:
        targets = [target for target in targets if target['id'] != row.get('subject')]

    def eligible(action):
        if (action == current or action_channel(action, row.get('bodyPart')) != channel
                or (current == 'idle' or linked) and action not in linked):
            return False
        if action in PROP_ACTIONS or action in ('sit_up', 'press_pedal'):
            kinds = _OPERATION_KINDS.get(action)
            if action in ('write', 'pour', 'chop') and subjects.get(row.get('interactionTarget'), {}).get('kind') != 'prop':
                return False
            return any(target.get('kind') == 'prop' and
                       (not kinds or scene_prop_key(target.get('label')) in kinds) for target in targets)
        if action in PAIR_ACTIONS or action == 'listen':
            return any(target.get('kind') == 'human' and target.get('id') != row.get('subject')
                       for target in targets)
        return True

    return [action for action in item['schema']['enum'] if eligible(action)], target_path if coupled else None


async def review_execution(request, job, design, emit, prepare_execution):
    """Ask the repair model to compare source intent with the plan before Blender."""
    from .policy import DEFAULT_REPAIR_MODEL
    from ..contract_validation import contract_issues
    from ..scene_contract import array, obj
    from ..scene_direction import DIRECTION_SCHEMA
    from ..scene_response_adapter import extract_scene_object
    from ..scene_adapter_completion import apply_field_patches, missing_field_items, request_missing_fields
    from ..scene_contract import SceneValidationError
    from ..scene_recovery import recover_scene

    source = deduplicate_scenario_echo(job.get('scenePrompt') or job.get('request', ''))
    direction = job.get('sceneDirection')
    if job.get('executionPreflight') or direction is None or not source or (
            job.get('previsFallback') or {}).get('mode') == 'minimal':
        return design
    model = job.get('repairModel') or DEFAULT_REPAIR_MODEL
    support = (job.get('sceneState') or {}).get('supportValidation') or {}
    support_issues = support.get('issues', [])
    report = {'model': model, 'status': 'unverified', 'issues': []}
    job['executionPreflight'] = report
    schema = obj({
        'status': {'type': 'string', 'enum': ['matched', 'issues_found', 'unverified']},
        'issues': {**array(obj({
            'path': {'type': 'string', 'maxLength': 120},
            'message': {'type': 'string', 'maxLength': 300},
            'evidence': {'type': 'string', 'maxLength': 240},
        })), 'maxItems': 10},
    })
    coarse_previs = bool(job.get('regenerateIncomplete'))
    if coarse_previs:
        findings = schema['properties']['issues']['items']
        findings['properties']['scope'] = {'type': 'string', 'enum': ['essential', 'proxy_detail']}
        findings['required'].append('scope')
    execution = {key: design[key] for key in (
        'scenes', 'tracks', 'initialOwnership', 'spatialContext', 'appearanceDefaults',
    ) if key in design}
    if 'subjects' in design:
        execution['subjects'] = [
            {key: value for key, value in subject.items() if key not in ('color', 'shape')}
            for subject in design['subjects']
        ]
    dialogue = (job.get('sceneAdapter') or {}).get('dialogue') or {}
    support_summary = {}
    for issue in support_issues:
        key = (issue.get('subject'), issue.get('target') or issue.get('support'), issue.get('reason'))
        entry = support_summary.setdefault(key, {**issue, 'samples': 0})
        entry['samples'] += 1
    body = {
        'model': model, 'max_output_tokens': 1800,
        'instructions': (
            ('Review ONLY the blocking-level requirements of the preview. Report issues only for missing scenes, '
             'gross body blocking (travel, posture changes and major interactions with registered objects), '
             'required subjects, necessary object relationships, explicit camera or '
             'scene timing requirements, and missing dialogue words, speaker or vocal window. '
             'Never report fine-grained performance details. Ignore facial expressions, emotion, subtle gaze, '
             'small hand and body motions, self-contact or adjustments to the actor’s own wardrobe or body, '
             'incidental gesture timing and tone nuances. A generic gesture or a static pose is sufficient for '
             'a beat whose only requested motions are such details. Ignore soundtrack and wardrobe rendering. '
             'Invented or unsupported physical contact with a registered object is a blocking mismatch. '
             'Check whether reach, hold and ownership refer to the object actually handled in the source. '
             'Proximity or gaze at an object does not justify contact. Cite the source phrase that identifies '
             'the actual interaction or describes the object as a visual or spatial reference. '
             'If one phrase contains both gross blocking and details, review only the gross blocking. '
             'If you classify a detail, its scope is proxy_detail; use essential only for the '
             'blocking-level requirements above. Return matched when those requirements are satisfied. '
             if coarse_previs else
             'Use dialogue.cues to verify exact words, speaker, time and delivery. Still check vocal windows, '
             'coarse reactions and gaze, actual ownership, and authored clothing in appearanceDefaults and '
             'scene appearance changes. ')
            + 'Compare the user source to the prepared previs execution before rendering. Review dimensions, '
            'physical support, initial ownership, and travel direction when interpreting the source. '
            'Python checks execution schema, timing and numeric support samples. '
            'Focus on unsupported or conflicting meaning, missing essential action, subject, target or shot. '
            'Use the supplied Python findings for physical issues rather than repeating their calculations. '
            'Vocal execution tracks represent timing and motion; spoken text belongs in dialogue.cues. '
            'The Blender proxy does not output soundtrack, synthesized vocals or fine facial acting; '
            'its mannequin also does not render authored wardrobe. '
            'Held vocal props with a vocal grip follow the vocal track at runtime. '
            'Distinguish missing intent from ordinary proxy rendering limits. Each issue must cite a verbatim '
            'source excerpt. For an incorrect existing field give its exact path in authoredFieldIndex; '
            'use an empty path for omissions or ambiguity. Return findings only, with no new design or coordinates. '
            'Use matched only when you found no issue or uncertainty within the review scope.'
        ),
        'input': json.dumps({
            'source': source, 'execution': execution, 'pythonSupportChecks': list(support_summary.values()),
            'dialogue': {key: dialogue.get(key, []) for key in ('cues', 'issues')},
            'authoredFieldIndex': {
                'subjects': [row['id'] for row in direction.get('subjects', [])],
                'beats': [{'card': beat.get('card'), 'actions': [
                    {key: row[key] for key in ('subject', 'action', 'target') if key in row}
                    for row in beat.get('actions', [])
                ]} for beat in direction.get('beats', [])],
                'relations': [{key: row[key] for key in ('subject', 'target', 'kind', 'scope') if key in row}
                              for row in direction.get('relations', [])],
                'initialOwnership': direction.get('initialOwnership', []),
                'requirements': [
                    row for row in direction.get('requirements', [])
                    if isinstance(row.get('sourceQuote'), str)
                    and row['sourceQuote'].strip() and row['sourceQuote'] in source
                ],
            },
        }, ensure_ascii=False, separators=(',', ':')),
        'text': {'format': {'type': 'json_schema', 'name': 'previs_execution_review', 'strict': True, 'schema': schema}},
    }
    report['inputChars'] = len(body['input'])
    timings = job.setdefault('pipelineTiming', {})
    review_started = time.monotonic()
    try:
        response = await request('responses', body, stage_label='프리비즈 실행 전 AI 검증')
        review = extract_scene_object(response)
        if contract_issues(review, schema):
            raise ValueError('invalid_execution_review')
        report['actualModel'] = response.get('model') or model
        essential = [row for row in review['issues'] if row.get('scope') != 'proxy_detail']
        report['issues'] = [
            {'kind': 'ai_execution_preflight', 'status': 'mismatch',
             'path': row['path'].removeprefix('authoredFieldIndex.'),
             'message': row['message'], 'sourceQuote': row['evidence']}
            for row in essential if row['evidence'].strip() and row['evidence'] in source
        ]
        if len(report['issues']) != len(essential):
            report['issues'].append({'kind': 'ai_execution_preflight', 'status': 'unverified',
                                     'message': '일부 AI 검증 결과의 원문 근거를 확인하지 못했습니다.'})
        report['status'] = ('issues_found' if any(row['status'] == 'mismatch' for row in report['issues'])
                            else 'matched' if not report['issues'] and (
                                review['status'] == 'matched' or (
                                    review['status'] == 'issues_found' and review['issues'] and not essential))
                            else 'unverified')
    except (ValueError, TypeError, KeyError, AttributeError, RuntimeError,
            TimeoutError, ConnectionError, httpx.HTTPError) as error:
        report['errorType'] = type(error).__name__
    finally:
        timings['ai_execution_preflight'] = time.monotonic() - review_started
    if report['status'] == 'unverified' and not report['issues']:
        report['issues'].append({'kind': 'ai_execution_preflight', 'status': 'unverified',
                                 'message': '실행 전 AI 검증 결과를 확인하지 못했습니다.'})
    for issue in report['issues'][:8]:
        detail = ' '.join(str(issue.get('message') or issue['kind']).split())[:240]
        emit('log', f"[previs-feedback] 검수 발견 · {detail} · 수정 경로={issue.get('path') or '미지정'}")
    if (job.get('regenerateIncomplete') and not job.get('executionAgentEnabled')
            or job.get('executionAgentEnabled') and report['status'] == 'unverified'):
        emit('log', '[previs-feedback] 필드 보정 생략 · ' + (
            '에이전트 꺼짐·재생성 경로' if not job.get('executionAgentEnabled') else '검수 미확인'))
        emit('log', f"[previs-validation] 실행 전 AI 검증 · {report['status']} · 문제 {len(report['issues'])}건")
        emit('checkpoint', None)
        return design
    relations = direction.get('relations') or []
    repair_findings, support_paths = {}, set()
    for row in report['issues']:
        path = row.get('path', '')
        if row.get('status') != 'mismatch' or not row.get('sourceQuote'):
            continue
        indices = re.match(r'beats\[(\d+)\]\.actions\[(\d+)\]', path)
        if indices:
            beat, action = map(int, indices.groups())
            beats = direction.get('beats') or []
            if beat >= len(beats) or action >= len(beats[beat].get('actions') or []):
                continue
        if _REVIEW_FIELDS.fullmatch(path):
            repair_findings[path] = row
        match = re.fullmatch(r'(relations\[(\d+)\])(?:\.(?:target|kind|scope))?', path)
        if match and int(match[2]) < len(relations) and relations[int(match[2])].get('kind') == 'supported_by':
            for leaf in ('target', 'kind'):
                field = f'{match[1]}.{leaf}'
                repair_findings.setdefault(field, row)
                support_paths.add(field)
        action_row = re.fullmatch(r'beats\[\d+\]\.actions\[\d+\]', path)
        if action_row:
            repair_findings.setdefault(f'{path}.action', row)

    # Several sampled frames may describe the same authored support relation.
    # Send one set of fields and use only evidence already present in the source.
    support_pairs = {(row.get('subject'), row.get('target') or row.get('support')) for row in support_issues}
    for index, relation in enumerate(relations):
        evidence = relation.get('evidence')
        if (relation.get('kind') != 'supported_by' or (relation.get('subject'), relation.get('target')) not in support_pairs
                or not isinstance(evidence, str) or not evidence.strip() or evidence not in source):
            continue
        for leaf in ('target', 'kind', 'scope'):
            field = f'relations[{index}].{leaf}'
            support_paths.add(field)
            repair_findings.setdefault(field, {
                'sourceQuote': evidence,
                'message': 'Fix the physically unsupported relation. Choose a registered support and source-backed scope.',
            })
    items = []
    skipped_fields = []
    coupled_actions = {}
    subjects = {row['id']: row for row in direction.get('subjects', [])}
    for path, finding in repair_findings.items():
        field_error = SceneValidationError([{'path': path, 'message': 'required field missing'}])
        fields = missing_field_items(field_error, direction, finding['sourceQuote'], DIRECTION_SCHEMA)
        for item in fields:
            item['context'].update(issue=finding['message'])
            if match := _REVIEW_ACTION_FIELD.fullmatch(path):
                beat = int(match[2])
                authored = direction['beats'][beat]['actions'][int(match[3])]
                if not any(track.get('subject') == authored.get('subject')
                           and track.get('action') == authored.get('action')
                           and track.get('sourceBeat', beat) == beat
                           for track in design.get('tracks', [])):
                    skipped_fields.append({'path': path, 'reason': 'execution_track_missing'})
                    target_path = f'{match[1]}.target'
                    if (target_path in repair_findings and
                            repair_findings[target_path]['sourceQuote'] == finding['sourceQuote']):
                        coupled_actions[path] = target_path
                    continue
                actions, target_path = _feasible_action_replacements(item, direction, repair_findings, subjects)
                if not actions:
                    skipped_fields.append({'path': path, 'reason': 'no_executable_action_replacement'})
                    if target_path:
                        coupled_actions[path] = target_path
                    continue
                item['schema']['enum'] = actions
                if target_path:
                    coupled_actions[path] = target_path
            if path in support_paths:
                index = int(path.split('[', 1)[1].split(']', 1)[0])
                item['context'].update(operation='resolve_physical_support',
                    relation={key: relations[index].get(key) for key in ('subject', 'target', 'kind', 'scope')})
            if path.endswith('.target'):
                item['context']['subjects'] = [
                    {key: obj[key] for key in ('id', 'label', 'kind') if key in obj}
                    for obj in direction.get('subjects', []) if path not in support_paths or obj.get('kind') == 'prop'
                ]
            items.append(item)
    indexed = {item['path']: item for item in items}
    for action_path, target_path in coupled_actions.items():
        if action_path in indexed and target_path in indexed:
            for path in (action_path, target_path):
                indexed[path]['repairGroup'] = action_path
        else:
            for path in (action_path, target_path):
                if indexed.pop(path, None):
                    skipped_fields.append({'path': path, 'reason': 'incomplete_action_target_group'})
    if report['issues'] and not indexed:
        reasons = sorted({row['reason'] for row in skipped_fields})
        emit('log', '[previs-feedback] 필드 보정 호출 생략 · 실행 가능한 수정 경로 0개'
             + (' · ' + ', '.join(reasons) if reasons else ''))
    repair_started = time.monotonic()
    try:
        patches = await request_missing_fields(request, job, list(indexed.values()), {}, preflight=True)
    finally:
        timings['ai_execution_preflight_repair'] = time.monotonic() - repair_started
    if skipped_fields:
        report.setdefault('repair', {'used': 0, 'status': 'skipped_no_executable_fields',
                                     'paths': [], 'applied': []}).setdefault('skippedFields', []).extend(skipped_fields)
    repair = report.get('repair', {})
    if patches:
        for path, value in list(patches.items()):
            if path.endswith('.target') and (value != 'camera' or path.startswith('relations[')):
                field = next(item for item in items if item['path'] == path)
                if value not in {row['id'] for row in field['context']['subjects']}:
                    repair.setdefault('fieldRejections', []).append({'path': path, 'reason': 'unregistered_target'})
                    del patches[path]
        for action_path, target_path in coupled_actions.items():
            confirmed_paths = {action_path, target_path}.intersection(patches)
            if not confirmed_paths:
                continue
            if len(confirmed_paths) == 2:
                candidate = apply_field_patches(direction, {target_path: patches[target_path]})
                feasible, _ = _feasible_action_replacements(indexed[action_path], candidate, {}, subjects)
                if patches[action_path] in feasible:
                    continue
            for path in confirmed_paths:
                repair.setdefault('fieldRejections', []).append(
                    {'path': path, 'reason': 'incompatible_action_target_group'})
                patches.pop(path, None)
        patches = {path: value for path, value in patches.items()
                   if apply_field_patches(direction, {path: value}) != direction}
        repair['applied'] = list(patches)
        if not patches:
            repair['revalidation'] = {'status': 'rejected', 'reason': 'no_effective_change'}
    if patches:
        candidate_job = deepcopy(job)
        try:
            candidate = apply_field_patches(direction, patches)
            recovered = recover_scene(candidate, source=source, duration=job['duration'],
                                      titles=job.get('scenarioTitles') or ())
            candidate_job['sceneDirection'] = recovered['direction']
            candidate_design = prepare_execution(recovered['execution'], candidate_job, lambda *_: None)

            if job.get('executionAgentEnabled'):
                from .execution_assets import bind_execution_assets
                candidate_design = bind_execution_assets(candidate_job, candidate_design)
                if (candidate_job.get('previsAssetBindings') != job.get('previsAssetBindings') or
                        {s['id'] for s in candidate_design['subjects']} != {s['id'] for s in design['subjects']}):
                    raise ValueError('candidate_binding_changed')

            from ..scene_contract import action_channel

            def track_keys(plan, *, compare_action=True):
                return sorted((t['subject'], t.get('channel') or action_channel(t['action'], t.get('bodyPart')),
                               t['start'], t['end'], t['action'] if compare_action else '') for t in plan['tracks'])

            allow_action_patch = any(path.endswith('.action') for path in patches)
            if (track_keys(candidate_design, compare_action=not allow_action_patch)
                    != track_keys(design, compare_action=not allow_action_patch)
                    or candidate_design['scenes'] != design['scenes']
                    or candidate_job['sceneState'].get('supportValidation', {}).get('issues')):
                raise ValueError('prepared_execution_revalidation_failed')
        except (ValueError, TypeError, KeyError, AttributeError, RuntimeError) as error:
            repair.update(applied=[], revalidation={
                'status': 'rejected', 'errorType': type(error).__name__,
            })
        else:
            job.update(candidate_job)
            report = job['executionPreflight']
            report['repair']['revalidation'] = {'status': 'accepted', 'scope': 'execution_preflight'}
            report['patchedPaths'] = list(patches)
            report['issues'] = [row for row in report['issues']
                                if not any(repair_findings[path] == row for path in patches)]
            report['status'] = 'issues_found' if report['issues'] else 'patched_pending_measurement'
            design = candidate_design
            support_issues = []
    for issue in support_issues:
        report['issues'].append({**issue, 'kind': 'python_support_preflight', 'status': 'mismatch',
                                 'message': '실행 전 지지·이동 경로 검증 미충족'})
    if support_issues:
        report['status'] = 'issues_found'
        for issue in support_issues[:3]:
            if issue.get('reason') == 'unresolved_support_exit' and isinstance(issue.get('start'), (int, float)):
                emit('log', f"[previs-validation] 지지면을 벗어나는 경로 · {issue.get('subject', '?')} · {issue['start']:.3f}초")
    if report['issues'] or report.get('patchedPaths'):
        paths = report.get('patchedPaths') or []
        emit('log', '[previs-feedback] 설계 반영 · patchedPaths=' + str(paths))
    if (repair := report.get('repair')) is not None:
        emit('log', f"[previs-validation] 실행 전 보정 · {(repair.get('revalidation') or {}).get('status', repair['status'])}"
                    f" · 요청 필드 {len(repair.get('paths', []))}건 · 적용 {len(repair.get('applied', []))}건"
                    f" · 생략 {len(repair.get('skippedFields', []))}건")
    emit('log', f"[previs-validation] 실행 전 AI 검증 · {report['status']} · 문제 {len(report['issues'])}건")
    emit('checkpoint', None)
    return design


def record_measurements(job, validation, critical, measurement_failed):
    """Keep measured outcomes together with the proposal in the existing archive."""
    report = job.setdefault('executionPreflight', {})
    audit = validation.get('requiredMeasurements') or {}
    checked = bool(audit.get('checks')) and not measurement_failed
    report['agentResult'] = {
        'patchedPaths': list(report.get('patchedPaths', [])),
        'measurement': ('unverified' if not checked else
                        'issues_found' if critical or not validation.get('passed') else 'passed'),
        'remainingIssues': deepcopy(critical),
        'measurementIssues': deepcopy(audit.get('issues', [])),
    }
