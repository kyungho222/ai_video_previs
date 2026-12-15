import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from . import generation


def make_job():
    return {
        'id': 'test', 'request': 'A person sits on a bench, then stands.',
        'duration': 5, 'aspect': '16:9', 'chatModel': 'gemma',
        'objectRegistry': {'objects': []},
    }


def make_analysis():
    return {
        'setting': 'A bench on level ground.',
        'continuity': 'Keep the actor and bench in the same scene.',
        'unresolved': [],
        'phases': [{
            'firstFrame': 1, 'lastFrame': 120, 'sourceSection': 0,
            'staging': 'The actor starts seated on the bench.',
            'action': 'Put both feet on the ground, then stand.',
            'camera': 'Fixed full shot with the feet visible.',
            'verification': 'Check seat contact before standing.',
        }],
    }


def test_code_and_repair_consume_one_validated_analysis():
    job = make_job()
    calls = []
    models = []

    async def request(path, body, *, stage_label):
        models.append(body['model'])
        if len(models) == 3:
            correction = json.loads(body['input'][1]['content'])
            assert correction['remoteError'] == 'Correct the pose.'
            assert correction['previousSource'].strip().endswith('result = 2')
        calls.append((stage_label, json.loads(body['input'][0]['content'])))
        if len(calls) == 1:
            return {'status': 'completed', 'output_text': json.dumps(make_analysis())}
        return {'output_text': 'import bpy\nresult = ' + str(len(calls))}

    async def run():
        await generation.generate_script(request, job, lambda *_: None)
        job['chatModel'] = 'another-model'
        await generation.generate_script(request, job, lambda *_: None, repair='Correct the pose.')
        assert models == ['gemma'] * 3

    asyncio.run(run())
    assert [stage for stage, _ in calls] == [generation.ANALYSIS_STAGE, generation.STAGE, generation.STAGE]
    assert calls[1][1]['sceneAnalysis'] == calls[2][1]['sceneAnalysis'] == make_analysis()


@pytest.mark.parametrize('invalid', ['frame_gap', 'unresolved', 'truncated'])
def test_incomplete_analysis_continues_to_code(invalid):
    job = make_job()
    analysis = make_analysis()
    if invalid == 'frame_gap':
        analysis['phases'][0]['lastFrame'] = 90
    elif invalid == 'unresolved':
        analysis['unresolved'] = ['The actor placement is unresolved.']
    incomplete = {
        'status': 'incomplete' if invalid == 'truncated' else 'completed',
        'output_text': json.dumps(analysis),
    }
    request = AsyncMock(side_effect=[incomplete, incomplete, {'output_text': 'import bpy\n'}])
    asyncio.run(generation.generate_script(request, job, lambda *_: None))
    assert [call.kwargs['stage_label'] for call in request.await_args_list] == [
        generation.ANALYSIS_STAGE, generation.ANALYSIS_STAGE, generation.STAGE,
    ]
    assert job['directBlenderAnalysis']['status'] == 'incomplete'
    code_request = json.loads(request.await_args.args[1]['input'][0]['content'])
    assert code_request['analysisIssue'] == job['directBlenderAnalysis']['issue']
    assert code_request['scenario'] == job['request']
    if invalid != 'truncated':
        assert code_request['analysisDraft'] == analysis
    assert job['blenderScript']['generatedCode'] == 'import bpy\n'


def test_user_revision_combines_previous_script_and_new_request():
    job = make_job()
    job.update(request='Keep the camera fixed.', scenePrompt='A seated person stands. Keep the camera fixed.')
    job['baseSnapshot'] = {'blenderScript': {'code': 'import bpy\nresult = {}\n'},
                           'directBlenderAnalysis': {'status': 'completed', 'plan': make_analysis()}}
    request = AsyncMock(side_effect=[
        {'output_text': json.dumps(make_analysis())},
        {'output_text': 'import bpy\nresult = {"fixed": True}\n'},
    ])
    asyncio.run(generation.generate_script(request, job, lambda *_: None))
    first, second = [json.loads(call.args[1]['input'][0]['content']) for call in request.await_args_list]
    assert first['scenario'] == job['scenePrompt']
    assert first['latestRevision'] == job['request']
    assert first['previousAnalysis'] == make_analysis()
    assert second['previousScript'] == job['baseSnapshot']['blenderScript']['code']
    assert second['latestRevision'] == job['request']


def test_analysis_call_failure_can_still_generate_code():
    job = make_job()
    request = AsyncMock(side_effect=[
        RuntimeError('Analysis request failed'), {'output_text': 'import bpy\n'},
    ])
    asyncio.run(generation.generate_script(request, job, lambda *_: None))
    assert job['directBlenderAnalysis']['status'] == 'incomplete'
    assert request.await_args.kwargs['stage_label'] == generation.STAGE


@pytest.mark.parametrize('ranges', [[(0, 60), (61, 120)], [(0, 59), (60, 119)]])
def test_analysis_normalizes_zero_based_frames_before_calling_the_model_again(ranges):
    job = make_job()
    analysis = make_analysis()
    phase = analysis['phases'][0]
    analysis['phases'] = [dict(phase, firstFrame=start, lastFrame=end) for start, end in ranges]
    request = AsyncMock(side_effect=[
        {'structuredContent': analysis},
        {'output_text': 'import bpy\n'},
    ])

    asyncio.run(generation.generate_script(request, job, lambda *_: None))

    plan = job['directBlenderAnalysis']['plan']
    assert [(p['firstFrame'], p['lastFrame']) for p in plan['phases']] == [(1, 60), (61, 120)]
    assert analysis['phases'][0]['firstFrame'] == 0
    assert request.await_count == 2


@pytest.mark.parametrize('problem', ['unseen_shot', 'geometry', 'visual', 'missing_camera'])
def test_quality_warnings_render_without_ai_repair(monkeypatch, problem):
    from . import execution

    monkeypatch.setattr(execution, 'RENDER_QUALITY_CHECK_ENABLED', True, raising=False)
    job = make_job()
    job.update(blenderScript={'code': 'import bpy'}, composition={'state': 'building'})
    script = {'sha256': 'test', 'bytes': 10}
    operation = {'status': 'succeeded', 'revisionAfter': 1, 'sceneSequenceAfter': 1}
    issue = {'kind': 'focus_out_of_frame', 'object': 'Head', 'camera': 'Camera', 'frame': 1}
    facts = {
        'resolution': [512, 288], 'resolutionPercent': 100, 'engine': 'BLENDER_WORKBENCH',
        'fps': 24, 'frames': [1, 120, 1], 'meshCount': 2, 'camera': 'Camera',
        'compositionIssues': [issue] if problem in {'unseen_shot', 'geometry'} else [],
        'unusableShots': [{'camera': 'Camera', 'frame': 1, 'targets': ['Head']}] if problem == 'unseen_shot' else [],
    }
    if problem == 'missing_camera':
        facts['camera'] = None
    finalizer = AsyncMock(return_value={})
    generate = AsyncMock(return_value=script)
    for name, value in {
        'generate_script': generate, 'ensure_project': AsyncMock(return_value='project'),
        'submit_scene': AsyncMock(return_value=operation), 'inspect_scene': AsyncMock(return_value=(operation, facts)),
        'render_review_frames': AsyncMock(return_value=(operation, [], [])),
        'review_scene': AsyncMock(return_value={'status': 'issues_found', 'detail': 'Pose differs'}),
        'finalize_current_previs': finalizer, 'claim_code_repair': lambda *_: False,
    }.items():
        monkeypatch.setattr(execution, name, value)

    result = execution.execute_direct_previs(None, None, job, None, lambda *_: None)
    if problem == 'missing_camera':
        with pytest.raises(RuntimeError, match='렌더링 가능한 장면 없음'):
            asyncio.run(result)
        finalizer.assert_not_awaited()
        return
    asyncio.run(result)
    finalizer.assert_awaited_once()
    generate.assert_awaited_once()
    gate = job['sceneRenderGate']
    assert gate['status'] == 'ready_with_warnings'
    expected = {
        'unseen_shot': 'shot_focus_never_visible',
        'geometry': 'focus_out_of_frame',
        'visual': 'direct_blender_visual_review',
    }
    assert any(row['kind'] == expected[problem] for row in gate['issues'])


def test_material_factory_reuses_material_and_still_accepts_rgba():
    from types import SimpleNamespace

    class Material:
        pass

    def new_material(name):
        material = Material()
        material.name = name
        return material

    source = '''import bpy
def build_scene():
    def make_surface(name, shade):
        mat = bpy.data.materials.new(name=name)
        mat.diffuse_color = shade
        return mat
    surface = make_surface("skin", (0.8, 0.6, 0.5, 1.0))
    return surface, make_surface("limb", surface)
'''
    normalized = generation.extract_script({'output_text': source})
    assert generation.extract_script({'output_text': normalized}) == normalized

    bpy = SimpleNamespace(types=SimpleNamespace(Material=Material),
                          data=SimpleNamespace(materials=SimpleNamespace(new=new_material)))
    scope = {'bpy': bpy}
    exec(normalized.removeprefix('import bpy\n'), scope)
    original, reused = scope['build_scene']()
    assert reused is original
    assert original.diffuse_color == (0.8, 0.6, 0.5, 1.0)


def test_material_factory_does_not_override_return_value_of_other_helpers():
    source = '''import bpy
def use_surface(name, shade):
    obj = bpy.data.objects.new(name, None)
    obj.diffuse_color = shade
    return obj
'''
    assert generation.extract_script({'output_text': source}) == source


@pytest.mark.parametrize('operator,args', [('light_add', "type='AREA'"), ('camera_add', "location=(0, 0, 2)")])
def test_unnamespaced_blender_creation_is_normalized(operator, args):
    src = f'import bpy\nbpy.ops.{operator}({args})\n'
    fixed = generation.extract_script({'output_text': src})
    assert fixed == f'import bpy\nbpy.ops.object.{operator}({args})\n'
    assert generation.extract_script({'output_text': fixed}) == fixed


@pytest.mark.parametrize('source', [
    'bpy.ops.light_add',
    'bpy.ops.light_add.poll()',
    'bpy.ops.render.render()',
])
def test_operator_normalization_keeps_other_access_restricted(source):
    with pytest.raises(ValueError, match='허용되지 않는'):
        generation.extract_script({'output_text': f'import bpy\n{source}\n'})


@pytest.mark.parametrize('path', ['bpy.scene.timeline_markers', 'bpy.data.markers', 'bpy.markers'])
def test_marker_creation_uses_current_scene(path):
    src = f'import bpy\n{path}.new("CUT", frame=1)\n'
    fixed = generation.extract_script({'output_text': src})
    assert fixed == "import bpy\nbpy.context.scene.timeline_markers.new('CUT', frame=1)\n"


@pytest.mark.parametrize('changed', [True, False])
def test_repeated_scene_headings_share_one_timeline(changed):
    job = make_job()
    original = ('# Example\n\n## Scene 1. Opening\nThe actor sits.\n\nCamera: wide.\n\n'
                '## Scene 2. Closing\nThe actor stands.\n\nCamera: close.')
    echoed = '# Example\n\n## Scene 1. Opening\nThe actor sits.\n\n## Scene 2. Closing\nThe actor stands.'
    if changed:
        echoed = echoed.replace('The actor stands.', 'The actor stays seated.')
    job['request'] = original + '\n\n추가 요청사항:\n' + echoed

    payload = generation.scene_input(job)

    assert payload['sourceSectionCount'] == 2
    assert payload['scenario'] == original
    assert payload.get('additionalRequirements') == (echoed if changed else None)
    assert job['request'].endswith(echoed)


@pytest.mark.parametrize(('aspect', 'resolution'), [('9:16', [288, 512]), ('16:9', [512, 288]),
                                                     ('1:1', [384, 384]), ('3:4', [330, 440])])
def test_initial_code_uses_server_resolution(aspect, resolution):
    from types import SimpleNamespace

    job = make_job()
    job['aspect'] = aspect
    raw = 'import bpy\nbpy.context.scene.render.resolution_x = 512\nbpy.context.scene.render.resolution_y = 912\n'
    request = AsyncMock(side_effect=[{'structuredContent': make_analysis()}, {'output_text': raw}])
    asyncio.run(generation.generate_script(request, job, lambda *_: None))

    payload = json.loads(request.await_args.args[1]['input'][0]['content'])
    assert payload['renderResolution'] == resolution
    record = job['blenderScript']
    assert record['generatedCode'] == raw
    render = SimpleNamespace()
    bpy = SimpleNamespace(context=SimpleNamespace(scene=SimpleNamespace(render=render, objects=[])))
    exec(record['code'].removeprefix('import bpy\n'), {'bpy': bpy})
    assert [render.resolution_x, render.resolution_y, render.resolution_percentage] == [*resolution, 100]


def test_direct_script_preserves_primitive_geometry_on_empty_placeholder():
    script = """import bpy
mesh = bpy.data.meshes.new('HeadMesh')
mesh.from_pydata([(0, 0, 0)], [], [])
bpy.ops.mesh.primitive_uv_sphere_add()
head = bpy.context.active_object
head.name = 'Head'
head.data = mesh
other.data = mesh
"""
    fixed = generation.extract_script({'output_text': script})
    assert 'mesh.edges or mesh.polygons' in fixed
    assert 'not head.data.polygons' in fixed
    assert '\n    head.data = mesh\n' in fixed
    assert '\nother.data = mesh\n' in fixed


def test_direct_script_binds_unassigned_explicit_cuts_in_camera_order():
    script = """import bpy
def build_scene():
    bpy.ops.object.camera_add()
    opening = bpy.context.active_object
    bpy.context.scene.timeline_markers.new('START', 1)
    bpy.ops.object.camera_add()
    incoming = bpy.context.active_object
    bpy.context.scene.timeline_markers.new('CUT_MEDIUM', 73)
    bpy.context.scene.timeline_markers.new('CHECK:pose', 80)
    bpy.context.scene.camera = opening
build_scene()
"""
    fixed = generation.extract_script({'output_text': script})
    assert "timeline_markers['START'].camera = opening" in fixed
    assert "timeline_markers['CUT_MEDIUM'].camera = incoming" in fixed
    assert "timeline_markers.new('CHECK:pose', frame=80)" in fixed
    assert "timeline_markers['CHECK:pose'].camera" not in fixed
    ambiguous = generation.extract_script({'output_text': script.replace(
        'scene.camera = opening', 'scene.camera = incoming')})
    assert "timeline_markers['START'].camera" not in ambiguous


def test_direct_script_keeps_explicit_cut_bindings():
    script = """import bpy
bpy.ops.object.camera_add()
opening = bpy.context.active_object
bpy.ops.object.camera_add()
incoming = bpy.context.active_object
bpy.context.scene.timeline_markers.new('START', frame=1).camera = incoming
bpy.context.scene.timeline_markers.new('CUT_MEDIUM', frame=73).camera = opening
bpy.context.scene.camera = opening
"""
    assert generation.extract_script({'output_text': script}) == script


@pytest.mark.parametrize('duplicate', [False, True])
def test_generated_targets_resolve_only_unique_rendered_bone_parts(duplicate):
    from types import SimpleNamespace

    from .composition import BIND_GENERATED_TARGETS

    class SceneObject(dict):
        def __init__(self, **attributes):
            super().__init__()
            self.__dict__.update(attributes)

    class SceneObjects(list):
        def get(self, name):
            return next((obj for obj in self if obj.name == name), None)

    rig = SceneObject(type='ARMATURE', name='Rig')
    head = SceneObject(name='Mesh_Head', type='MESH', parent=rig, parent_type='BONE',
                       parent_bone='Head', hide_render=False, data=SimpleNamespace(polygons=[1]))
    shot = SceneObject(name='Camera', type='CAMERA')
    shot['previs_focus_objects'] = 'Head\nUnknown'
    marker = SimpleNamespace(name='CHECK:MOTION|Head|look', camera=None)
    objects = SceneObjects([rig, head, shot])
    if duplicate:
        other = SceneObject(**vars(head))
        other.name = 'OtherHead'
        objects.append(other)
    scene = SimpleNamespace(objects=objects, timeline_markers=[marker])
    exec(BIND_GENERATED_TARGETS, {'bpy': SimpleNamespace(context=SimpleNamespace(scene=scene))})
    expected = 'Head' if duplicate else 'Mesh_Head'
    assert shot['previs_focus_objects'] == expected + '\nUnknown'
    assert marker.name == f'CHECK:MOTION|{expected}|look'


def test_direct_script_preserves_primitive_world_midpoint_during_bone_parenting():
    script = """import bpy
for head, tail, bone in parts:
    bpy.ops.mesh.primitive_cube_add()
    part = bpy.context.object
    part.location = ((head[0] + tail[0]) / 2, (head[1] + tail[1]) / 2, (head[2] + tail[2]) / 2)
    part.parent = rig
    part.parent_type = 'BONE'
    part.parent_bone = bone
"""
    fixed = generation.extract_script({'output_text': script})
    assert fixed.index('previsBindWorldMatrix = part.matrix_world.copy()') < fixed.index('part.parent = rig')
    assert fixed.index('part.parent_bone = bone') < fixed.index('part.matrix_world = previsBindWorldMatrix')
    local_pose = script.replace(
        "((head[0] + tail[0]) / 2, (head[1] + tail[1]) / 2, (head[2] + tail[2]) / 2)",
        "(0, 0, 0.15)")
    assert generation.extract_script({'output_text': local_pose}) == local_pose


@pytest.mark.parametrize('target', ['dawn_light_data', 'dawn_light_obj.data'])
def test_direct_script_allows_literal_type_on_proven_light_data(target):
    script = f"""import bpy
dawn_light_data = bpy.data.lights.new('Dawn', type='POINT')
dawn_light_obj = bpy.data.objects.new('Dawn', dawn_light_data)
{target}.type = 'SUN'
"""
    assert generation.extract_script({'output_text': script}) == script


@pytest.mark.parametrize('change', [
    "cam.type = 'SUN'",
    "dawn_light_data.type = unknown",
    "dawn_light_data.type = 'MESH'",
    "dawn_light_obj.data = other\ndawn_light_obj.data.type = 'SUN'",
    "dawn_light_data = other\ndawn_light_data.type = 'SUN'",
])
def test_direct_script_still_rejects_unproven_type_changes(change):
    script = ("import bpy\ndawn_light_data = bpy.data.lights.new('Dawn', 'POINT')\n"
              "dawn_light_obj = bpy.data.objects.new('Dawn', dawn_light_data)\n" + change)
    with pytest.raises(ValueError, match=r'\.type'):
        generation.extract_script({'output_text': script})


def test_repeated_syntax_errors_restart_code_from_the_same_analysis():
    from copy import deepcopy

    job = make_job()
    calls = []
    events = []
    drafts = iter(("import bpy\nvalue = )", "import bpy\nvalue = (", "import bpy\nresult = {}"))

    async def request(path, body, *, stage_label):
        calls.append(deepcopy(body))
        if stage_label == generation.ANALYSIS_STAGE:
            return {'structuredContent': make_analysis()}
        return {'output_text': next(drafts)}

    asyncio.run(generation.generate_script(request, job, lambda kind, value: events.append((kind, value))))
    targeted = json.loads(calls[2]['input'][1]['content'])
    assert "unmatched ')'" in targeted['validatorError']
    assert targeted['syntaxLocation'] == {'line': 2, 'column': 9, 'sourceLine': 'value = )'}
    clean = json.loads(calls[3]['input'][1]['content'])
    assert 'previousSource' not in clean
    assert json.loads(calls[3]['input'][0]['content'])['sceneAnalysis'] == make_analysis()
    assert any(kind == 'log' and '새 코드 작성' in value for kind, value in events)


def test_direct_previs_skips_render_quality_checks_by_default(monkeypatch):
    from . import execution

    job = make_job()
    job.update(blenderScript={'code': 'import bpy'}, composition={'state': 'building'})
    operation = {'status': 'succeeded', 'revisionAfter': 1, 'sceneSequenceAfter': 1}
    facts = {
        'resolution': [512, 288], 'resolutionPercent': 100, 'engine': 'BLENDER_WORKBENCH',
        'fps': 24, 'frames': [1, 120, 1], 'meshCount': 2, 'camera': 'Camera',
    }
    requests = []

    async def invoke(client, name, arguments, emit):
        requests.append(arguments['code'])
        return {'operation': {**operation, 'id': arguments['operationId'],
                              'projectId': 'project', 'revisionBefore': 1, 'result': facts}}

    finalizer = AsyncMock(return_value={})
    stills = AsyncMock()
    visual_review = AsyncMock()
    for name, value in {
        'generate_script': AsyncMock(return_value={'sha256': 'test'}),
        'ensure_project': AsyncMock(return_value='project'),
        'submit_scene': AsyncMock(return_value=operation),
        'invoke': invoke, 'render_review_frames': stills, 'review_scene': visual_review,
        'finalize_current_previs': finalizer,
    }.items():
        monkeypatch.setattr(execution, name, value)
    output = asyncio.run(execution.execute_direct_previs(None, None, job, None, lambda *_: None))
    assert len(requests) == 1
    assert "'meshCount'" in requests[0]
    assert 'compositionIssues' not in requests[0]
    stills.assert_not_awaited()
    visual_review.assert_not_awaited()
    finalizer.assert_awaited_once()
    assert output['directBlenderVisualReview']['status'] == 'disabled'
    assert job['sceneRenderGate']['status'] == 'ready'

def test_direct_helpers_catch_missing_camera_aim_and_shadowed_helpers():
    import ast

    for source in (
        'camera = bpy.data.cameras.new("shot")',
        'def previs_aim(camera, targets, frame): pass',
    ):
        with pytest.raises(ValueError, match=generation.HELPER_CONTRACT_ERROR):
            generation.validate_scene_helpers(ast.parse(source))
    generation.validate_scene_helpers(ast.parse(
        'camera = bpy.data.cameras.new("shot")\nprevis_aim(camera, [head], 1)'))

def test_duplicate_scene_helper_uses_supplied_function_without_ai_retry():
    source = """import bpy
def build(camera, head):
    def previs_aim(cam, meshes, at):
        pass
    previs_aim(camera, [head], 1)
"""
    job = make_job()
    request = AsyncMock(side_effect=[{'structuredContent': make_analysis()}, {'output_text': source}])
    asyncio.run(generation.generate_script(request, job, lambda *_: None))
    assert request.await_count == 2
    assert job['blenderScript']['code'].count('def previs_aim(') == 1
    assert 'previs_aim(camera, [head], 1)' in job['blenderScript']['generatedCode']


def test_duplicate_scene_helper_with_incompatible_call_identifies_missing_argument():
    with pytest.raises(ValueError, match='missing a required argument.*frame'):
        generation.use_supplied_scene_helpers(
            'def previs_aim(cam, pos): pass\nprevis_aim(cam, pos)')


def test_direct_vector_assignment_reports_axis_count_and_preserves_valid_forms():
    import ast
    from . import generation

    for name in ('location', 'dimensions', 'scale', 'rotation_euler'):
        with pytest.raises(ValueError, match=rf'1행 · obj\.{name} · 필요 3개, 입력 1개'):
            generation.validate_scene_helpers(ast.parse(f'obj.{name} = (0.5,)'))
    generation.validate_scene_helpers(ast.parse(
        'obj.scale = (s, s, s)\nobj.rotation_euler[2] = angle\nobj.location = (*xy, z)'
    ))


@pytest.mark.parametrize('line, label', [(None, '실행 행 미제공'), (72, '72행')])
def test_remote_vector_error_logged_at_repair_limit(monkeypatch, line, label):
    from . import execution

    error = {'code': 'PYTHON_EXCEPTION', 'message': 'sequences of dimension 0 should contain 3 items, not 1'}
    if line is not None:
        error['lineNumber'] = line
    operation = {'id': 'op-test', 'status': 'failed', 'error': error}
    monkeypatch.setattr(execution, 'generate_script', AsyncMock(return_value={}))
    monkeypatch.setattr(execution, 'ensure_project', AsyncMock(return_value='project'))
    monkeypatch.setattr(execution, 'submit_scene', AsyncMock(return_value=operation))
    job = make_job()
    job['directBlenderRepairCount'] = generation.MAX_REPAIRS
    logs = []
    with pytest.raises(RuntimeError, match='렌더링 가능한 장면 없음'):
        asyncio.run(execution.execute_direct_previs(None, None, job, None, lambda _, value: logs.append(value)))
    assert any(f'필요 3개, 입력 1개 · {label} · 원격 작업 op-test' in msg for msg in logs if msg)


def test_animated_human_with_only_root_parented_parts_requires_rig_helpers():
    import ast

    source = '''rig['previs_character'] = True
bone = rig.data.bones[name]
mesh.location = Vector(bone.head) + offset
mesh.parent = rig
rig.pose.bones[name].keyframe_insert(data_path="rotation_euler")
'''
    with pytest.raises(ValueError, match="articulated human missing previs_limb, previs_part"):
        generation.validate_scene_helpers(ast.parse(source))
    generation.validate_scene_helpers(ast.parse(source.replace("previs_character", "articulated_prop")))


def test_character_group_preserves_bone_children_and_loose_objects():
    import ast
    from types import SimpleNamespace
    from .validation import preserve_pose_bindings

    source = '''def group(rig, head, prop):
    root = {}
    root['previs_character'] = True
    for obj in (head, prop, rig):
        obj.parent = root
    return root
'''
    tree = ast.parse(source)
    assert preserve_pose_bindings(tree)
    env = {}
    exec(compile(ast.fix_missing_locations(tree), 'generated.py', 'exec'), env)
    rig = SimpleNamespace(parent_type='OBJECT')
    head = SimpleNamespace(parent_type='BONE', parent=rig)
    prop = SimpleNamespace(parent_type='OBJECT')
    root = env['group'](rig, head, prop)
    assert head.parent is rig
    assert prop.parent is root and rig.parent is root


def test_euler_pose_defaults_leave_explicit_and_mixed_channels_untouched():
    import ast
    from .validation import preserve_pose_bindings

    source = '''def animate(rig):
    arm = rig.pose.bones['arm']
    head = rig.pose.bones['head']
    hand = rig.pose.bones['hand']
    arm.rotation_euler[1] = 0.3
    head.rotation_mode = 'ZYX'
    head.rotation_euler = (0, 0.2, 0)
    hand.rotation_quaternion = (1, 0, 0, 0)
    hand.rotation_euler = (0, 0, 0)
'''
    tree = ast.parse(source)
    assert preserve_pose_bindings(tree)
    result = ast.unparse(ast.fix_missing_locations(tree))
    assert "arm.rotation_mode = 'XYZ'" in result
    assert result.count('.rotation_mode =') == 2
    assert "head.rotation_mode = 'ZYX'" in result


def test_phase_action_checks_are_scoped_and_old_plans_are_readable():
    from .composition import action_inspection_code

    plan = make_analysis()
    payload = {'durationSeconds': 5, 'fps': 24, 'sourceSectionCount': 0}
    assert action_inspection_code('BASE', plan['phases']) == 'BASE'
    check = {'kind': 'support', 'first': 70, 'last': 70, 'a': 'pelvis', 'b': 'seat'}
    plan['phases'][0]['actionChecks'] = [check]
    assert generation.validate_analysis(plan, payload) == plan
    assert 'seat' in action_inspection_code('BASE', plan['phases'])
    check['last'] = 121
    with pytest.raises(ValueError, match='동작 측정'):
        generation.validate_analysis(plan, payload)


@pytest.mark.parametrize('agent_enabled', [False, True])
def test_measured_action_failure_reaches_existing_repair(monkeypatch, agent_enabled):
    from . import execution

    op = {'status':'succeeded', 'revisionAfter': 1, 'sceneSequenceAfter': 1}
    facts = {'resolution':[512,288], 'resolutionPercent':100, 'engine':'BLENDER_WORKBENCH',
             'meshCount':3, 'camera':'shot', 'frames':[1,120,1], 'fps':24}
    facts['compositionIssues'] = []
    defect = {'kind':'contact','reason':'parts_separated','frame':60,'a':'hand_a','b':'hand_b','gap':0.15}
    inspect = AsyncMock(side_effect=[(op, dict(facts, actionIssues=[defect])), (op, dict(facts, actionIssues=[]))])
    generate = AsyncMock(return_value={'sha256':'test'})
    for name, value in {'ensure_project': AsyncMock(return_value='project'), 'generate_script':generate,
                        'submit_scene':AsyncMock(return_value=op), 'inspect_scene':inspect,
                        'finalize_current_previs':AsyncMock(return_value={})}.items():
        monkeypatch.setattr(execution,name,value)
    job = dict(make_job(), composition={}, blenderScript={}, executionAgentEnabled=agent_enabled)
    asyncio.run(execution.execute_direct_previs(None,None,job,None,lambda *_:None))
    assert str(defect) in generate.await_args.kwargs['repair']
    if agent_enabled:
        assert [r['issues'] for r in job['directBlenderAgentReviews']] == [[defect], []]
    assert job['directBlenderRepairCount'] == 1


def test_camera_focus_metadata_uses_existing_targets_without_model_retry():
    job = make_job()
    source = '''import bpy
bpy.ops.object.camera_add()
cam = bpy.context.object
cam['previs_focus_objects'] = 'subject'
'''
    request = AsyncMock(side_effect=[{'structuredContent': make_analysis()}, {'output_text': source}])
    asyncio.run(generation.generate_script(request, job, lambda *_: None))
    code = job['blenderScript']['code']
    assert 'def previs_aim(' in code and 'def previs_recover_camera_aim()' in code
    assert request.await_count == 2
    assert not job.get('directBlenderRepairCount')


@pytest.mark.parametrize('depth', ['0.4', '0.4 if long else 0.3'])
def test_fixed_length_cylinder_can_be_attached_to_a_bone(depth):
    source = f'''import bpy
def add_part(rig, bone, long):
    bpy.ops.mesh.primitive_cylinder_add(depth={depth})
    prop = bpy.context.object
    prop.parent = rig
    prop.parent_type = "BONE"
    prop.parent_bone = bone
'''
    job = make_job()
    request = AsyncMock(side_effect=[{'structuredContent': make_analysis()}, {'output_text': source}])
    asyncio.run(generation.generate_script(request, job, lambda *_: None))
    assert 'primitive_cylinder_add' in job['blenderScript']['generatedCode']
    assert request.await_count == 2
    assert not job.get('directBlenderRepairCount')


def test_duplicate_context_marker_call_normalized_before_remote_validation():
    source = "import bpy\nbpy.context.context.scene.timeline_markers.new('CUT', 32)"
    result = generation.extract_script({'output_text': source})
    assert "bpy.context.scene.timeline_markers.new('CUT', frame=32)" in result
    with pytest.raises(ValueError, match='허용되지 않는'):
        generation.extract_script({'output_text': 'import bpy\nbpy.context.context.unknown()'})


def test_attachment_keeps_material_and_uses_supplied_duplicate_helper():
    source = 'def previs_limb(): pass\nprevis_attach_mesh(mesh, rig, bone_name)\n'
    normalized, _ = generation.checked_scene_helpers(source)
    assert 'def previs_limb' not in normalized
    assert 'previs_attach_mesh(mesh, rig, bone_name)' in normalized


def test_dynamic_vector_error_reports_generated_source_location():
    class FakeMesh:
        def __setattr__(self, name, value):
            raise ValueError("sequences of dimension 0 should contain 3 items, not 1")

    source = 'size = (2,)\nmesh.scale = size\n'
    with pytest.raises(ValueError, match=r'generatedCode line 2: mesh.scale = size'):
        exec(generation.locate_blender_writes(source, 'generatedCode'), {'mesh': FakeMesh()})
