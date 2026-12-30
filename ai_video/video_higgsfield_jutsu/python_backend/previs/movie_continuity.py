"""Resolve and apply measured movie-clip boundaries."""

from math import degrees
from pathlib import Path
from tempfile import TemporaryDirectory

from ..resources.scene_props import scene_prop_key
from ..storage.media_archive import ArchiveError
from ..video.errors import VideoError


def load_movie_opening(archive, context):
    reference = context.get('previousPrevis')
    if reference is None:
        return None, None
    if not reference:
        raise VideoError('연속 클립을 만들려면 직전 클립의 프리비즈를 먼저 생성하세요.', status_code=422)
    ident, index = reference['jobId'], reference['mediaIndex']
    prior = archive.scene_reference(ident)
    identity = prior.get('movieProductionContext') or {}
    runtime = (prior.get('serverSceneCorrection') or {}).get('runtime') or {}
    boundary = runtime.get('movieBoundary') or {}
    closing = boundary.get('closing')
    if (identity.get('projectId') != context['projectId']
            or identity.get('clipId') != reference['clipId'] or not closing):
        raise VideoError('직전 프리비즈의 Blender 종료 상태가 없습니다. 직전 클립을 다시 생성하세요.', status_code=422)
    if (prior.get('previsFallback') or {}).get('mode') == 'minimal':
        # A minimal scene can continue an existing clip if Blender actually inherited its cast.
        inherited = set(boundary.get('inheritedSubjects') or ())
        actors = {key for key, row in closing['subjects'].items() if row['kind'] == 'human'}
        if (not boundary.get('sourceJobId') or not inherited & actors
                or (reference['carryCamera'] and not boundary.get('inheritedCamera'))):
            raise VideoError('직전 프리비즈의 간소화 장면에서 이어갈 인물 또는 카메라 상태가 확인되지 않았습니다. 직전 클립을 다시 생성하세요.', status_code=422)
    from ..spatial.spatial_guides import image_data_url
    from ..video.media import inspect_video
    from ..video.segments import extract_boundary_frame

    try:
        source = archive.previs(ident, index)['path']
        with TemporaryDirectory() as directory:
            target = Path(directory) / 'opening.png'
            extract_boundary_frame(source, inspect_video(source)['duration'], target, fps=24)
            image = image_data_url(target, 768)
    except (ArchiveError, OSError, ValueError, VideoError) as error:
        raise VideoError('직전 프리비즈의 마지막 화면을 읽을 수 없습니다.', status_code=422) from error
    return {**closing, 'sourceJobId': ident, 'camera': closing.get('camera') if reference['carryCamera'] else None}, image


def movie_opening_plan(plan, opening):
    if not opening:
        return None
    # Candidate IDs only have clip-local meaning. Require the same label as well.
    matches = {}
    subjects = {subject['id']: subject for subject in plan['subjects']}
    previous_subjects = opening['subjects']
    supported = {row.get('support') for ident, row in previous_subjects.items() if ident in subjects}
    # A seated subject or a holder may still need a prop omitted by the next design.
    for ident, previous in previous_subjects.items():
        if (ident not in subjects and previous['kind'] == 'prop'
                and (ident in supported or subjects.keys() & previous['holders'].keys())
                and previous.get('definition')):
            subject = dict(previous['definition'])
            plan['subjects'].append(subject)
            subjects[ident] = subject
    for ident, previous in previous_subjects.items():
        subject = subjects.get(ident)
        if not subject or subject['kind'] != previous['kind']:
            continue
        if ident.startswith(('candidate_', 'spatial_')) and subject['label'] != previous['label']:
            continue
        matches[ident] = {key: value for key, value in previous.items() if key != 'definition'}
        if previous.get('definition', {}).get('size') is not None:
            subject['size'] = previous['definition']['size']
        if previous['kind'] == 'prop' and previous.get('componentValue') not in (None, 0):
            prop_type = scene_prop_key(subject)
            if prop_type in ('door','fridge'):
                subject['doorInitialOpen'] = True
            if prop_type == 'book':
                subject['bookInitialOpen'] = True
        subject['position'] = previous['root'][0]
        subject['yaw'] = degrees(previous['root'][1][2])
        if subject['kind'] == 'human' and previous.get('posture'):
            initial = {**(subject.get('initialState') or {}), 'posture': previous['posture']}
            initial.pop('supportTarget', None)
            if previous.get('support') in subjects:
                initial['supportTarget'] = previous['support']
            subject['initialState'] = initial
    ownership = [row for row in plan.get('initialOwnership', ()) if row['prop'] not in matches]
    for prop, row in matches.items():
        for owner, hand in row['holders'].items():
            if owner in matches and hand in ('left', 'right'):
                ownership.append({'prop': prop, 'owner': owner, 'hand': hand, 'evidence': 'prior Blender frame'})
    if ownership or 'initialOwnership' in plan:
        plan['initialOwnership'] = ownership
    return {**opening, 'subjects': matches}
