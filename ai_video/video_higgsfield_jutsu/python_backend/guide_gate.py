"""Keep guide quality warnings advisory while protecting identity and required media."""

GATE_POLICY_VERSION = 'guide-gate-v4-assets-on-conflict'
_CHECKS = ('castCountPreserved', 'assetIdentityPreserved', 'cameraCompositionPreserved',
           'sceneStatePreserved', 'locationContinuityPreserved', 'proxyShapesRemoved')
_USABLE = ('generated', 'invalid', 'excluded', 'verified', 'unverified')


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


def guide_decision(guide, *, force=False, image_available=None):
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
            'failedFields': [key for key in _CHECKS if verification.get(key) is False],
            'missingFields': [key for key in _CHECKS if key not in verification],
            'invalidFields': [key for key in _CHECKS if key in verification and type(verification[key]) is not bool],
            'geometryStatus': geometry.get('status'),
            'modelCameraCompositionPreserved': geometry.get('modelCameraCompositionPreserved')}
