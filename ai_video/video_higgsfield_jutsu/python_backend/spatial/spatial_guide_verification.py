"""Guide response parsing, semantic checks and geometry diagnostics."""
import json
import logging
from copy import deepcopy
import httpx
from ..video.errors import GuideError
from ..scene.contract_validation import contract_issues

def _response_diagnostic_error(message, code, response, *, json_error=None):
    error = GuideError(message)
    status = response.get('status') if isinstance(response, dict) else None
    output = response.get('output') if isinstance(response, dict) else None
    output = output if isinstance(output, list) else []
    parts = [part for item in output if isinstance(item, dict)
             for part in (item.get('content') if isinstance(item.get('content'), list) else [])
             if isinstance(part, dict) and part.get('type') == 'output_text']
    error.guide_diagnostic = {'code': code,
        'responseStatus': status if status in ('completed', 'incomplete', 'failed', 'in_progress', 'queued') else None,
        'outputItems': len(output), 'textParts': len(parts)}
    if isinstance(json_error, json.JSONDecodeError):
        error.guide_diagnostic['jsonErrorPosition'] = json_error.pos
    return error


def guide_verification_diagnostic(error, *, model, index):
    result = {'stage': 'guide_verification', 'index': index, 'model': model,
              'errorType': type(error).__name__, 'code': 'verification_error'}
    details = getattr(error, 'guide_diagnostic', {})
    for key in ('code', 'responseStatus', 'outputItems', 'textParts', 'jsonErrorPosition', 'missingFields', 'invalidFields', 'responseShape', 'structuralKeys', 'wrapperKeys', 'checkValues', 'contractIssues'):
        if key in details:
            result[key] = details[key]
    if isinstance(error, httpx.HTTPStatusError):
        result['httpStatus'] = error.response.status_code
    return result


def read_json_response(response):
    if response.get("status") not in (None, "completed"):
        raise _response_diagnostic_error("공간 가이드 분석 응답이 완료되지 않았습니다.", 'response_incomplete', response)
    try:
        text = "".join(
            part.get("text", "")
            for item in response.get("output", [])
            for part in item.get("content", [])
            if part.get("type") == "output_text"
        )
        return json.loads(text)
    except (ValueError, AttributeError, TypeError) as error:
        raise _response_diagnostic_error("공간 가이드 분석 응답을 해석할 수 없습니다.", 'invalid_json', response, json_error=error) from None


VERIFY_SCHEMA = {
    "type": "object",
    "properties": {
        **{
            name: {"type": "boolean"}
            for name in (
                "assetIdentityPreserved",
                "cameraCompositionPreserved",
                "proxyShapesRemoved",
                "castCountPreserved",
                "locationContinuityPreserved",
                "sceneStatePreserved",
            )
        },
        "issues": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "assetIdentityPreserved",
        "cameraCompositionPreserved",
        "proxyShapesRemoved",
        "castCountPreserved",
        "locationContinuityPreserved",
        "sceneStatePreserved",
        "issues",
    ],
    "additionalProperties": False,
}


def geometry_warning_summary(issues, subject_labels=None, *, model_camera_composition_preserved=None):
    """Keep production warnings short while naming the measurements that were uncertain."""
    from ..service.pipeline_log import log_message

    def percent(value):
        return f'{value * 100:.3f}'.rstrip('0').rstrip('.') + '%'

    details = []
    for issue in issues[:5]:
        kind = issue.get('kind')
        if kind == 'estimated_geometry_disagreement' and all(key in issue for key in (
                'id', 'centerDelta', 'allowedCenterDelta', 'heightRatio', 'allowedHeightRatio')):
            lower, upper = issue['allowedHeightRatio']
            ident = log_message(issue['id'])[:48]
            name = log_message((subject_labels or {}).get(issue['id'], ''))[:100]
            label = f'{name} · 에셋 {ident}' if name and name != ident else ident
            exceeded = []
            if issue['centerDelta'] > issue['allowedCenterDelta']:
                exceeded.append('중심 위치')
            if not lower <= issue['heightRatio'] <= upper:
                exceeded.append('화면 높이')
            fields = [label]
            if exceeded:
                fields.append('허용 범위 이탈 ' + '·'.join(exceeded))
            fields.extend((f"중심차이 {percent(issue['centerDelta'])} (허용 {percent(issue['allowedCenterDelta'])})",
                           f"높이비 {percent(issue['heightRatio'])} (허용 {percent(lower)[:-1]}~{percent(upper)})"))
            for key, description in (('sourceBox', '프리비즈 박스'), ('observedBox', 'AI 추정 박스')):
                if isinstance(box := issue.get(key), list) and len(box) == 4:
                    fields.append(f"{description} {json.dumps(box, separators=(',', ':'))}")
            if '화면 높이' in exceeded and all(
                isinstance(box, list) and len(box) == 4 and all(type(edge) in (int, float) for edge in box)
                for box in (issue.get('sourceBox'), issue.get('observedBox'))
            ):
                _, source_top, _, source_bottom = issue['sourceBox']
                _, observed_top, _, observed_bottom = issue['observedBox']
                top_delta = round(observed_top - source_top, 6)
                bottom_delta = round(observed_bottom - source_bottom, 6)

                def signed_points(delta):
                    return ('+' if delta > 0 else '') + percent(delta) + 'p'

                fields.extend((
                    f'화면 높이 {percent(source_bottom - source_top)} → {percent(observed_bottom - observed_top)}',
                    f'윗변 {percent(source_top)} → {percent(observed_top)} ({signed_points(top_delta)})',
                    f'아랫변 {percent(source_bottom)} → {percent(observed_bottom)} ({signed_points(bottom_delta)})',
                ))
                if issue['heightRatio'] < lower:
                    fields.append(f'높이 감소 기여: 윗변 {percent(top_delta)}p, 아랫변 {percent(-bottom_delta)}p')
                if type(model_camera_composition_preserved) is bool:
                    fields.append('AI 구도 판정 유지' if model_camera_composition_preserved else 'AI 구도 판정 불일치')
                fields.append('실제 크기 축소와 관측 박스 누락은 좌표만으로 구분 불가')
            details.append(' · '.join(fields))
        elif kind == 'observation_identity_mismatch':
            details.append(f"객체 ID 불일치: 기대 {len(issue['expectedIds'])}/관측 {len(issue['receivedIds'])}")
        elif kind == 'coordinate_unconfirmed':
            index = issue.get('index')
            path = f'observations[{index}].bbox' if type(index) is int else 'observations.bbox'
            reason = issue.get('reason', kind)
            message = ('좌표 단위를 확인할 수 없거나 변환 후 범위를 벗어남'
                       if reason == 'coordinate_units_unknown_or_out_of_bounds' else log_message(reason)[:80])
            details.append(f"{path}: {message}")
        else:
            path = log_message(issue.get('path', 'observations'))[:80]
            message = log_message(issue.get('message', kind or 'unknown'))[:80]
            details.append(f'{path}: {message}')
    if len(issues) > 5:
        details.append(f'+{len(issues) - 5}건')
    return '; '.join(details) or '-'


def guide_measurement_format_only(verification):
    """A malformed measurement alone is not evidence that pixels need regenerating."""
    return (isinstance(verification, dict)
        and verification.get('issues') == []
        and all(verification.get(key) is True for key in VERIFY_SCHEMA['required'] if key != 'issues')
        and verification.get('geometryReview', {}).get('evidence') ==
            'uninterpretable_model_geometry_not_a_measured_composition_failure')


async def verify_guide_response(analyze, prompt, images, *, model, index, expected_geometry=None):
    """Inspect the single response; never infer a missing check passed."""
    attempts = []
    schema = deepcopy(VERIFY_SCHEMA)
    coordinate_contract = {'version':'guide-bbox-yxyx-1000-v1',
                           'bboxFormat':'yxyx','coordinateSpace':'0..1000'}
    if expected_geometry:
        schema['properties']['observations'] = {'type':'array','items':{
            'type':'object','properties':{'id':{'type':'string'},'visible':{'type':'boolean'},
            'bbox':{'type':'array','items':{'type':'number','minimum':0,'maximum':1},'minItems':4,'maxItems':4},
            'bboxFormat':{'type':'string','enum':['xyxy']},
            'coordinateSpace':{'type':'string','enum':['normalized']}},
            'required':['id','visible','bbox','bboxFormat','coordinateSpace'],'additionalProperties':False}}
        schema['required'].append('observations')
        prompt += (' Measure each listed entity IN THE GENERATED GUIDE independently: return observations '
            'with the exact same id (never a character name), visible and one flat bbox '
            '[y_min,x_min,y_max,x_max], four integers on 0..1000, the SAME contract as asset mapping. '
            'Declare bboxFormat="yxyx" and coordinateSpace="0..1000". '
            'These are scaled image coordinates, never pixels. Python converts them to internal normalized xyxy. '
            'For a subject absent from the generated guide, return visible=false and bbox=[0,0,0,0]. '
            'Enclose the ENTIRE VISIBLE person, '
            'including hair/head, shoulders, torso and every visible limb; never measure only trousers or a lower-body panel. '
            'Do not copy source boxes. '
            'Compare current-frame framing and relative spacing; do not widen a medium shot into a full shot. '
            'Source geometry (yxyx, 0..1000): '+json.dumps([
                {**row,'bbox':[round(row['bbox'][i]*1000) for i in (1,0,3,2)]}
                for row in expected_geometry],ensure_ascii=False))
    # The wire schema and internal validation use different, explicit contracts.
    request_schema = deepcopy(schema)
    if expected_geometry:
        fields = request_schema['properties']['observations']['items']['properties']
        fields['bbox']['items'] = {'type':'integer','minimum':0,'maximum':1000}
        fields['bboxFormat']['enum'] = ['yxyx']
        fields['coordinateSpace']['enum'] = ['0..1000']
    for attempt in (1,):
        value = deepcopy(await analyze('spatial_guide_verification', request_schema, prompt, images))
        required = schema['required']
        path = []
        wrappers = ('result', 'verification', 'data', 'analysis', 'output')
        structural_keys = ('type', 'properties', 'required', 'additionalProperties', 'schema', '$schema',
                           'checks', 'results', 'assessment', 'summary', 'reason', 'status')
        present_structure = [key for key in structural_keys if isinstance(value, dict) and key in value]
        response_shape = ('schema_definition' if isinstance(value, dict) and value.get('type') == 'object'
                          and isinstance(value.get('properties'), dict) else 'other')
        wrapper_keys = [key for key in wrappers if isinstance(value, dict) and key in value]
        # A wrapper is unambiguous only when it contains one fully-typed result
        # and the outer object does not itself provide partial verification data.
        if isinstance(value, dict) and not (set(value) & set(required)):
            candidates = []
            def visit(node, parent):
                if not isinstance(node, dict) or len(parent) > 2:
                    return
                semantic_schema = deepcopy(VERIFY_SCHEMA)
                if all(key in node for key in semantic_schema['required']) and not contract_issues(node,semantic_schema,allow_extra=True):
                    candidates.append((parent, node))
                    return
                if set(node) & set(required):
                    return
                for key in wrappers:
                    if key in node:
                        visit(node[key], parent + [key])
            visit(value, [])
            if len(candidates) == 1:
                path, value = candidates[0]
        raw_observations = deepcopy(value.get('observations')) if isinstance(value, dict) else None
        coordinate_notes = []
        if expected_geometry:
            from .mapping_coordinates import normalize_verification_observations
            value, coordinate_notes = normalize_verification_observations(value,
                bbox_format=coordinate_contract['bboxFormat'], coordinate_space=coordinate_contract['coordinateSpace'])
        missing = [key for key in required if not isinstance(value, dict) or key not in value]
        schema_issues = contract_issues(value, schema, allow_extra=True)
        invalid = [key for key in required if key not in missing and any(
            issue['path'] == key or issue['path'].startswith(key + '[') for issue in schema_issues)]
        attempt_info = {'attempt': attempt, 'missingFields': missing, 'invalidFields': invalid,
                        'contractIssues': schema_issues,
                        'wrapperKeys': wrapper_keys,
                        'responseShape': response_shape, 'structuralKeys': present_structure,
                        'checkValues': {key: value[key] for key in required if key != 'issues'
                                        and isinstance(value, dict) and type(value.get(key)) is bool},
                        'extraFieldCount': len(set(value) - set(required)) if isinstance(value, dict) else 0}
        if path:
            attempt_info['normalizationPath'] = path
        if expected_geometry:
            attempt_info.update(rawObservations=raw_observations, coordinateNormalization=coordinate_notes,
                                coordinateContract=coordinate_contract)
            if any(note['kind']=='coordinate_normalized' for note in coordinate_notes):
                logging.getLogger('uvicorn.error').debug('[spatial-guide-verification] 좌표 정규화 · %s',
                    json.dumps({'index':index,'coordinateContract':coordinate_contract,
                                'coordinateNormalization':coordinate_notes},ensure_ascii=False))
        attempts.append(attempt_info)
        # Geometry is an estimate, independent of the six semantic verdicts.
        # Preserve valid verdicts when observations alone cannot be interpreted.
        if expected_geometry and not contract_issues(value, VERIFY_SCHEMA, allow_extra=True):
            geometry_issues = [issue for issue in schema_issues if issue['path'].startswith('observations')]
            geometry_issues.extend(note for note in coordinate_notes if note['kind']=='coordinate_unconfirmed')
            rows = value.get('observations')
            if isinstance(rows, list) and not geometry_issues:
                ids = [row['id'] for row in rows]
                expected_ids = [row['id'] for row in expected_geometry]
                if len(ids) != len(set(ids)) or set(ids) != set(expected_ids):
                    geometry_issues.append({'kind':'observation_identity_mismatch',
                                            'expectedIds':expected_ids, 'receivedIds':ids})
            if geometry_issues:
                value['geometryReview'] = {'status':'unverified', 'issues':geometry_issues,
                    'modelCameraCompositionPreserved':value['cameraCompositionPreserved'],
                    'evidence':'uninterpretable_model_geometry_not_a_measured_composition_failure'}
                return value, attempts
        if not schema_issues:
            if expected_geometry:
                observed={row['id']:row for row in value['observations']}
                geometry={'status':'matched_estimates','issues':[],
                    'modelCameraCompositionPreserved':value['cameraCompositionPreserved'],
                    'evidence':'model_estimated_result_bbox_vs_python_projection_not_calibrated_result_measurement'}
                for source in expected_geometry:
                    row=observed.get(source['id']);issue=None
                    if source.get('authoredOffscreen') and row is not None and row['visible']:
                        value['sceneStatePreserved'] = False
                        value['issues'].append(source['id'] + ': visible before its authored entrance')
                        continue
                    if row is None or row['visible']!=source['visible']:
                        issue='visibility or observation missing'
                    elif row['visible']:
                        a=source['bbox'];b=row['bbox']
                        if (not all(0<=v<=1 for v in b) or b[2]<=b[0] or b[3]<=b[1]):
                            issue='invalid generated bbox'
                        else:
                            center=max(abs((a[i]+a[i+2]-b[i]-b[i+2])/2) for i in (0,1))
                            scale=(b[3]-b[1])/max(.001,min(1,a[3])-max(0,a[1]))
                            if center>.12 or not .65<=scale<=1.5:
                                geometry['status']='unverified'
                                geometry['issues'].append({'id':source['id'],'kind':'estimated_geometry_disagreement',
                                    'sourceBox':a[:],'observedBox':b[:],'centerDelta':round(center,6),
                                    'heightRatio':round(scale,6),'allowedCenterDelta':.12,'allowedHeightRatio':[.65,1.5]})
                    if issue:
                        value['cameraCompositionPreserved']=False
                        value['issues'].append(source['id']+': '+issue+'; restore source composition')
                value['geometryReview']=geometry
            return value, attempts
        logging.getLogger('uvicorn.error').warning(
            '[spatial-guide-verification] 검증 응답 형식 오류 · %s',
            json.dumps({'index': index, 'model': model, **attempt_info}, ensure_ascii=False))
    error = GuideError('공간 가이드 검증 응답 형식이 올바르지 않습니다.')
    error.guide_diagnostic = {'code': 'invalid_verification_format',
                              'missingFields': attempts[-1]['missingFields'],
                              'invalidFields': attempts[-1]['invalidFields'],
                              'contractIssues': attempts[-1]['contractIssues'],
                              'responseShape': attempts[-1]['responseShape'],
                              'structuralKeys': attempts[-1]['structuralKeys'],
                              'wrapperKeys': attempts[-1]['wrapperKeys'],
                              'checkValues': attempts[-1]['checkValues']}
    error.verification_attempts = attempts
    raise error
