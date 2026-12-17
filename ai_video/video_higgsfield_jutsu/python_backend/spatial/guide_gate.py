"""Keep guide quality warnings advisory while protecting identity and required media."""

import re

GATE_POLICY_VERSION = 'guide-gate-v5-opening-count-advisory'
_CHECKS = ('castCountPreserved', 'assetIdentityPreserved', 'cameraCompositionPreserved',
           'sceneStatePreserved', 'locationContinuityPreserved', 'proxyShapesRemoved')
_USABLE = ('generated', 'invalid', 'excluded', 'verified', 'unverified')
_APPEARANCE_SOURCE = re.compile(
    r'(?P<asset>\basset(?:\s+identity)?\b|에셋)|'
    r'(?P<role>\b(?:requested[\s_]*appearance|prompt)\b|프롬프트)', re.I)
_AGE = re.compile(
    r'(?<!\d)(?P<decade>\d{1,2}0)\s*(?:s\b|대(?!사|화|로))'
    r'|(?<!\d)(?P<years>\d{1,3})\s*(?:세(?!대|기)|살|[- ]years?[- ]old\b)'
    r'|(?P<young>\byoung\s+(?:man|woman|adult)\b|젊은\s*(?:남성|여성|남자|여자))'
    r'|(?P<older>\belderly\b|노년|노인)', re.I)


def _age_range(description):
    match = _AGE.search(description)
    if not match:
        return None
    if match['decade'] or match['years']:
        number = int(match['decade'] or match['years'])
        return (number, number + (9 if match['decade'] else 0)) if number <= 120 else None
    return (18, 39) if match['young'] else (65, 120)


def _role_asset_age_conflict(issue):
    if not isinstance(issue, str):
        return False
    sources = list(_APPEARANCE_SOURCE.finditer(issue))
    ranges = {'asset': set(), 'role': set()}
    for index, source in enumerate(sources):
        end = sources[index + 1].start() if index + 1 < len(sources) else len(issue)
        age = _age_range(issue[source.end():end])
        if age:
            ranges[source.lastgroup].add(age)
    if len(ranges['asset']) != 1 or len(ranges['role']) != 1:
        return False
    (asset_low, asset_high), = ranges['asset']
    (role_low, role_high), = ranges['role']
    return asset_high < role_low or role_high < asset_low


def guide_failure_summary(guide, reason):
    """Build a user-facing explanation from known checks and supported evidence."""
    codes = {code.strip() for code in reason.split(',')}
    if 'guide_image_unavailable' in codes:
        status = guide.get('generationHttpStatus')
        if status == 401:
            return '공간 가이드 이미지 생성에 사용한 OpenAI 인증이 거부됐습니다 (HTTP 401).'
        if type(status) is int and 400 <= status < 600:
            return f'공간 가이드 이미지 생성 요청이 실패했습니다 (HTTP {status}).'
        return '사용할 수 있는 공간 가이드 이미지가 없습니다.'
    messages = []
    if codes & {'assetIdentityPreserved', 'APPEARANCE_CONFLICT'}:
        diagnostic = guide.get('verificationDiagnostic')
        verification = guide.get('verification')
        issues = diagnostic.get('issues') if isinstance(diagnostic, dict) else None
        if not issues and isinstance(verification, dict):
            issues = verification.get('issues')
        age_conflict = isinstance(issues, list) and any(_role_asset_age_conflict(issue) for issue in issues)
        messages.append('프롬프트의 배역과 에셋의 나이가 다릅니다.' if age_conflict else
                        '공간 가이드의 인물이 배정된 에셋과 일치하지 않습니다.')
    if 'castCountPreserved' in codes:
        messages.append('공간 가이드의 인원수가 프롬프트와 다릅니다.')
    return ' '.join(messages) or '공간 가이드 검증에 실패했습니다.'


def confirmed_guide_conflicts(guide):
    """A rejected check supplies evidence. Missing data alone does not."""
    verification = guide.get('verification')
    diagnostic = guide.get('verificationDiagnostic')
    verification = verification if isinstance(verification, dict) else {}
    diagnostic = diagnostic if isinstance(diagnostic, dict) else {}
    evidence = diagnostic.get('checkValues')
    evidence = evidence if isinstance(evidence, dict) else {}
    reported = diagnostic.get('failedFields')
    reported = reported if diagnostic.get('code') == 'verification_rejected' and isinstance(reported, list) else []
    flags = [key for key in _CHECKS
             if verification.get(key, evidence.get(key, False if key in reported else None)) is False]
    issues = verification.get('issues') or diagnostic.get('issues')
    if isinstance(issues, list) and any(isinstance(issue, str) and 'APPEARANCE_CONFLICT' in issue for issue in issues):
        flags.append('APPEARANCE_CONFLICT')
    return flags


def guide_decision(guide, *, force=False, image_available=None, opening_only=False):
    verification = guide.get('verification')
    verification = verification if isinstance(verification, dict) else {}
    geometry = verification.get('geometryReview')
    geometry = geometry if isinstance(geometry, dict) else {}
    known_image = guide.get('status') == 'unknown' and image_available is True
    usable = bool(guide.get('name')) and (guide.get('status') in _USABLE or known_image) and image_available is not False
    if not usable:
        return {'action': 'block', 'reason': 'guide_image_unavailable'}
    failed = [key for key in _CHECKS if verification.get(key) is False]
    missing = [key for key in _CHECKS if key not in verification]
    invalid = [key for key in _CHECKS if key in verification and type(verification[key]) is not bool]
    issues = verification.get('issues')
    clean = issues == []
    complete = not failed and not missing and not invalid and clean
    if complete and geometry.get('status') == 'unverified':
        return {'action': 'override', 'reason': 'geometry_measurement_unconfirmed'}
    if complete and guide.get('status') == 'verified':
        return {'action': 'allow', 'reason': 'verified'}
    # A malformed observations array must not erase independently typed checks.
    # Prefer the current complete verification over old diagnostic evidence.
    diagnostic = guide.get('verificationDiagnostic')
    diagnostic = diagnostic if isinstance(diagnostic, dict) else {}
    evidence = verification or diagnostic.get('checkValues') or {}
    evidence = evidence if isinstance(evidence, dict) else {}
    critical = [key for key in ('assetIdentityPreserved', 'castCountPreserved')
                if evidence.get(key) is False]
    if any(isinstance(issue, str) and 'APPEARANCE_CONFLICT' in issue
           for issue in (issues if isinstance(issues, list) else [])):
        critical.append('APPEARANCE_CONFLICT')
    if opening_only and 'castCountPreserved' in critical:
        critical.remove('castCountPreserved')
        if failed == ['castCountPreserved'] and not critical and not missing and not invalid:
            return {'action': 'override', 'reason': 'opening_cast_count_advisory'}
    if critical:
        return {'action': 'override' if force is True else 'block', 'reason': ', '.join(critical)}
    reason = (diagnostic.get('code') or ', '.join(failed) or ('missing_fields: ' + ', '.join(missing) if missing else '')
              or ('invalid_fields: ' + ', '.join(invalid) if invalid else '')
              or ('verification_issues' if not clean else '')
              or guide.get('verificationIssue') or 'verification_unconfirmed')
    return {'action': 'override', 'reason': str(reason)[:600]}


def guide_gate_diagnostic(guide, decision, *, force=False, image_available=None):
    verification = guide.get('verification')
    verification = verification if isinstance(verification, dict) else {}
    geometry = verification.get('geometryReview')
    geometry = geometry if isinstance(geometry, dict) else {}
    return {'policyVersion': GATE_POLICY_VERSION, 'index': guide.get('index'),
            'guideStatus': guide.get('status'), 'imageAvailable': image_available,
            'force': force is True, **decision,
            **({'generationHttpStatus': guide['generationHttpStatus']}
               if 'generationHttpStatus' in guide else {}),
            'failedFields': [key for key in _CHECKS if verification.get(key) is False],
            'missingFields': [key for key in _CHECKS if key not in verification],
            'invalidFields': [key for key in _CHECKS if key in verification and type(verification[key]) is not bool],
            'geometryStatus': geometry.get('status'),
            'modelCameraCompositionPreserved': geometry.get('modelCameraCompositionPreserved')}
