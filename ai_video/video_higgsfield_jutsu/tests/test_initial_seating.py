from itertools import combinations
from math import dist

import pytest

from ai_video.video_higgsfield_jutsu.python_backend.layout.initial_seating import resolve_initial_seating
from ai_video.video_higgsfield_jutsu.python_backend.spatial.camera_reference import unbound_camera_reference_ids
from ai_video.video_higgsfield_jutsu.python_backend.video.policy import wan_unlinked_object_directions


def subject(ident, kind, position, *, label='', size=(1, 1, 1)):
    return {'id': ident, 'kind': kind, 'label': label or ident, 'position': list(position),
            'size': list(size), 'yaw': 0,
            **({'initialState': {'posture': 'sitting'}} if kind == 'human' else {})}


def seating_relation(actor, kind, evidence):
    return {'subject': actor['id'], 'target': 'furniture', 'kind': kind,
            'scope': 'initial', 'referenceFrame': 'object', 'evidence': evidence}


@pytest.mark.parametrize('authored', [False, True])
def test_distinct_table_seats_keep_group_camera_and_reference_cast(authored):
    text = '남자 5인이 원형 테이블에 둘러앉아 있다. 카메라는 인물들의 얼굴이 보이게 한다.'
    actors = [subject(f'man_{i}', 'human', pos) for i, pos in
              enumerate(((0, 0, 0), (1, 1, 0), (-1, 1, 0), (0, -1.5, 0), (1.5, -.5, 0)))]
    table = subject('furniture', 'prop', (0, 0, 0), label='테이블', size=(1.5, 1.5, .8))
    cup = subject('cup', 'prop', (.2, .2, .8))
    idle = {'subject': actors[0]['id'], 'action': 'idle', 'start': 0, 'position': [0, 0, 0]}
    later = {'subject': actors[0]['id'], 'action': 'walk', 'start': 5, 'position': [3, 2, 0]}
    camera = {'framing': 'medium', 'focus': [actor['id'] for actor in actors[:2]]}
    scene = {'subjects': [*actors, table, cup], 'tracks': [idle, later], 'scenes': [{'camera': camera}]}
    distance = {'kind': 'distance', 'subject': actors[0]['id'], 'target': 'cup', 'distance': .3,
                'evidence': '건배를 한다'}
    relations = [distance] + ([seating_relation(actor, 'seated_around', text.split('.')[0])
                               for actor in actors] if authored else [])
    result, links, report = resolve_initial_seating(scene, relations, text, text)
    assert not report['issues'] and distance not in links
    points = [row['position'] for row in result['subjects'][:5]]
    assert all(max(abs(x), abs(y)) > .75 for x, y, _ in points)
    assert all(dist(a, b) >= .52 for a, b in combinations(points, 2))
    assert result['tracks'][0]['position'] == points[0]
    assert result['tracks'][1] == later
    assert result['scenes'][0]['camera']['focus'] == [row['id'] for row in actors]
    assert not unbound_camera_reference_ids(result['subjects'], (), ())
    assert not any('Unreferenced object man_' in line
                   for line in wan_unlinked_object_directions(result['subjects'], (), (), ()))


def test_shared_sofa_has_distinct_support_positions():
    text = '세 사람이 같은 소파에 앉아 있다.'
    actors = [subject(f'person_{i}', 'human', (0, 0, 0)) for i in range(3)]
    sofa = subject('furniture', 'prop', (0, 0, 0), label='소파', size=(3, 1, 1))
    scene = {'subjects': [*actors, sofa], 'tracks': [], 'scenes': []}
    relations = [seating_relation(actor, 'seated_along', text) for actor in actors]
    result, links, report = resolve_initial_seating(scene, relations, text, text)
    assert not report['issues']
    assert len({tuple(row['position']) for row in result['subjects'][:3]}) == 3
    assert {row['subject'] for row in links if row['kind'] == 'supported_by'} == {row['id'] for row in actors}


def test_wire_null_coordinates_are_delegated_only_for_opening_seats():
    from ai_video.video_higgsfield_jutsu.python_backend.scene.canonical_scene import CanonicalSceneError, normalize_scene

    text = '두 사람이 테이블에 둘러앉아 있다.'
    actor = subject('actor', 'human', (0, 0, 0))
    actor['position'] = None
    table = subject('furniture', 'prop', (2, 1, 0), label='테이블')
    raw = {'subjects': [actor, table], 'relations': [seating_relation(actor, 'seated_around', text)]}
    normalized, changes = normalize_scene(raw, request=text)
    assert normalized['subjects'][0]['position'] == [2, 1, 0]
    assert raw['subjects'][0]['position'] is None
    assert any(row['reason'] == 'initial_seating_anchor_seed' for row in changes)
    with pytest.raises(CanonicalSceneError):
        normalize_scene(raw, request='두 사람이 서 있다.')
