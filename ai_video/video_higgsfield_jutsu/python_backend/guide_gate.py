"""Distinguish estimated geometry warnings from failed required guide checks."""

GATE_POLICY_VERSION = 'guide-gate-v2-measurement-warning'
_CHECKS = ('castCountPreserved', 'assetIdentityPreserved', 'cameraCompositionPreserved',
           'sceneStatePreserved', 'locationContinuityPreserved', 'proxyShapesRemoved')
_USABLE = ('generated', 'invalid', 'excluded', 'verified', 'unverified')


def guide_decision(guide, *, force=False, image_available=None):
    verification = guide.get('verification')
    verification = verification if isinstance(verification, dict) else {}
    geometry = verification.get('geometryReview')
    geometry = geometry if isinstance(geometry, dict) else {}
    usable = bool(guide.get('name')) and guide.get('status') in _USABLE and image_available is not False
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
    reason = (', '.join(failed) or ('missing_fields: ' + ', '.join(missing) if missing else '')
              or ('invalid_fields: ' + ', '.join(invalid) if invalid else '')
              or ('verification_issues' if not clean else '')
              or guide.get('verificationIssue') or 'verification_unconfirmed')
    return {'action': 'override' if force is True else 'block', 'reason': str(reason)[:600]}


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
