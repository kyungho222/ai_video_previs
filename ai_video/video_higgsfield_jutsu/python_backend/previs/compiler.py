"""Compile validated scene data with packaged, reviewed Blender code only."""
import ast
import base64
import io
import json
import re
import tokenize
import zlib
from functools import lru_cache
from pathlib import Path
from ..integrations.cloud_python import select_runtime_dependencies
from ..resources.scene_interaction import _BODY_CONTROLLED, _HELD_TASKS
from ..resources.scene_motion import ENVIRONMENT_PROP_ACTIONS, PROP_INTERACTION_ACTIONS
from ..resources.scene_props import scene_prop_key
from ..scene.scene_contract import EXPRESSION_ACTIONS, PAIR_ACTIONS, validate_scene


def diagnostics_filename(job_id=None):
    if job_id is None:
        return 'previs-diagnostics.json'
    suffix = str(job_id).rsplit('-', 1)[-1]
    if not re.fullmatch(r'[A-Za-z0-9_]{1,64}', suffix):
        raise ValueError('진단 파일에 사용할 작업 ID가 올바르지 않습니다.')
    return 'previs-diagnostics-' + suffix + '.json'


@lru_cache(maxsize=24)
def _pack_runtime(source):
    # Runtime helpers are emitted as source to a bounded remote payload.
    # Their documentation stays in the original files.
    tree = ast.parse(source)
    docs = [(node.body[0], '') for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and len(node.body)>1 and ast.get_docstring(node) is not None
            and node.body[0].end_lineno < node.body[1].lineno]
    if docs:
        source = _replace_source_nodes(source, docs)
    lines = source.splitlines(keepends=True)
    start_of_statement = True
    depth = 0
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        kind, _, (row, col), _, line = token
        if kind == tokenize.INDENT:
            depth += 1
        elif kind == tokenize.DEDENT:
            depth -= 1
        elif kind == tokenize.NEWLINE:
            start_of_statement = True
        elif kind in (tokenize.COMMENT, tokenize.NL):
            if not line[:col].strip():
                lines[row - 1] = ''
            elif kind == tokenize.COMMENT:
                lines[row - 1] = lines[row - 1][:col].rstrip() + '\n'
        elif kind != tokenize.ENDMARKER and start_of_statement:
            lines[row - 1] = ' ' * depth + lines[row - 1][col:]
            start_of_statement = False
        elif kind != tokenize.ENDMARKER and col and not line[:col].strip():
            # Continuation indentation is not a block indent. String contents
            # stay inside their tokens and the AST check guards the result.
            lines[row - 1] = lines[row - 1][col:]
    packed = ''.join(lines)
    # Retain the reviewed source if packing changes any executable syntax or literal.
    try:
        if ast.dump(ast.parse(source)) == ast.dump(ast.parse(packed)):
            return packed
    except SyntaxError:
        pass
    return source


def _runtime_source(path):
    return _pack_runtime(path.read_text('utf-8'))


def _replace_source_nodes(source, replacements):
    """Use AST byte offsets so Korean labels and comments stay intact."""
    encoded = source.encode('utf-8')
    offsets = [0]
    for line in encoded.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line))
    for node, replacement in reversed(replacements):
        start = offsets[node.lineno - 1] + node.col_offset
        end = offsets[node.end_lineno - 1] + node.end_col_offset
        encoded = encoded[:start] + replacement.encode('utf-8') + encoded[end:]
    return encoded.decode('utf-8')


def _scene_prop_source(path, plan):
    source = path.read_text('utf-8')
    keys = {scene_prop_key(subject) for subject in plan['subjects']}
    tree = ast.parse(source)
    # Preserve geometry read directly by catalog helpers or by another definition.
    keys.update(('display','monitor','blackboard'))
    keys.update(node.slice.value for node in ast.walk(tree)
                if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name)
                and node.value.id == 'CATALOG' and isinstance(node.slice, ast.Constant)
                and isinstance(node.slice.value, str))
    replacements = []
    for statement in tree.body:
        table = None
        if (isinstance(statement, ast.Assign) and len(statement.targets)==1
                and isinstance(statement.targets[0], ast.Name) and statement.targets[0].id=='CATALOG'):
            table = statement.value
        call = statement.value if isinstance(statement, ast.Expr) else None
        if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                and isinstance(call.func.value, ast.Name) and call.func.value.id == 'CATALOG'
                and call.func.attr == 'update' and len(call.args) == 1 and not call.keywords):
            table = call.args[0]
        if not isinstance(table, ast.Dict):
            continue
        if not all(isinstance(key, ast.Constant) and isinstance(key.value, str)
                   and isinstance(value, ast.Tuple) and len(value.elts) == 2
                   for key, value in zip(table.keys, table.values)):
            continue
        # Resolve every scene label against the full catalog before filtering.
        # Keeping the winning key and the original order preserves alias ties.
        entries = [ast.get_source_segment(source, key) + ':' + ast.get_source_segment(source, value)
                   for key, value in zip(table.keys, table.values) if key.value in keys]
        replacements.append((table, '{' + ',\n'.join(entries) + '}'))
    return _pack_runtime(_replace_source_nodes(source, replacements))


class _UnusedBranchPruner(ast.NodeTransformer):
    """Remove unreachable equality checks in known action dispatch functions."""

    def __init__(self, variable, values, groups):
        self.variable = variable
        self.values = values
        self.groups = groups

    def visit_If(self, node):
        # A known-false first conjunct short-circuits the rest of the test.
        test = node.test
        if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And):
            test = test.values[0]
        if (isinstance(test, ast.Compare) and isinstance(test.left, ast.Name)
                and test.left.id == self.variable and len(test.ops) == 1):
            operation, right = test.ops[0], test.comparators[0]
            choices = None
            if isinstance(operation, ast.Eq) and isinstance(right, ast.Constant):
                choices = (right.value,)
            elif isinstance(operation, ast.In):
                if isinstance(right, ast.Name):
                    choices = self.groups.get(right.id)
                elif isinstance(right, ast.Tuple) and all(isinstance(item, ast.Constant) for item in right.elts):
                    choices = tuple(item.value for item in right.elts)
            if choices is not None and self.values.isdisjoint(choices):
                return self.visit(ast.Module(body=node.orelse, type_ignores=[])).body
        return self.generic_visit(node)


def _omit_runtime_calls(source, unused):
    """Drop calls to proven inactive features before resolving referenced functions."""
    if not unused:
        return source
    tree = ast.parse(source)
    statements = {node.value: node for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    replacements = [
        (statements[node], 'pass') if node in statements else (node, unused[node.func.id])
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in unused
    ]
    replacements.sort(key=lambda pair: (pair[0].lineno, pair[0].col_offset))
    return _replace_source_nodes(source, replacements)


def _specialized_source(path, inputs, groups=None, *, unused=None):
    source = path.read_text('utf-8')
    replacements = []
    for node in ast.parse(source).body:
        if isinstance(node, ast.FunctionDef) and node.name in inputs:
            variable, values = inputs[node.name]
            original = ast.dump(node)
            pruned = _UnusedBranchPruner(variable, values, groups or {}).visit(node)
            if ast.dump(pruned) != original:
                replacement = ast.unparse(pruned)
                try:
                    compile(replacement, str(path), 'exec')
                except SyntaxError:
                    continue  # Keep the reviewed definition if specialization leaves an invalid suite.
                replacements.append((node, replacement))
    source = _replace_source_nodes(source, replacements)
    return _pack_runtime(_omit_runtime_calls(source, unused))


def _interaction_source(path, actions, *, initial_hinge=False, has_passage=False):
    if actions.isdisjoint(PROP_INTERACTION_ACTIONS):
        # Shared interpolation still drives fixtures, attachments and placement.
        source = path.read_text('utf-8')
        names = {'_prop_ease'}
        if initial_hinge:
            names.add('_operation_geometry')
        if has_passage:
            names.add('_hinge_leaf_intersects')
        return _pack_runtime('\n'.join(ast.get_source_segment(source, node) for node in ast.parse(source).body
                                      if isinstance(node, ast.FunctionDef) and node.name in names) + '\n')
    # These helpers consume operation rows emitted only by the listed actions.
    operations = {
        '_scene_commit_prop_actuator': {'steer', 'shift_gear'},
        '_scene_commit_seat_belt': {'fasten_belt', 'unfasten_belt'},
        '_scene_commit_detached_prop': {'remove_bag'},
        '_scene_commit_worn_prop': {'wear_bag'},
        '_scene_commit_prop_screen': {'use_phone', 'zoom_phone', 'show_phone'},
        '_scene_commit_prop_component': {
            'open_door', 'close_door', 'open_drawer', 'close_drawer',
            'read_book', 'turn_page', 'close_book', 'press_button', 'open_slide', 'close_slide',
        },
        '_scene_commit_prop_translation': {'push', 'pull', 'remove_blanket'},
        '_scene_validate_toast_partners': {'toast'},
    }
    unused = {name: 'None' for name, triggers in operations.items() if actions.isdisjoint(triggers)}
    return _specialized_source(path, {
        '_interaction_grip_goal': ('name', actions),
        '_scene_interaction_requests': ('action', actions),
        '_scene_commit_prop_component': ('name', actions),
    }, {'ENVIRONMENT_PROP_ACTIONS': ENVIRONMENT_PROP_ACTIONS, '_BODY_CONTROLLED': _BODY_CONTROLLED},
        unused=unused)


def _motion_source(path, plan, actions, modes):
    unused = {}
    if modes.isdisjoint({'path_follow','within_area','around_object'}):
        unused['_measure_spatial_path_position'] = 'None'
        unused['_measure_spatial_path_progress'] = 'None'
    if actions.isdisjoint({'walk', 'run'}):
        unused['_scene_human_gait'] = '0'
    if 'jump' not in actions:
        unused['_scene_jump_pose'] = '(crouch, 0.)'
    if not any(track['action'] in ('walk', 'run', 'turn') and track.get('channel') in (None, 'movement')
               and not track.get('faceCamera') and track.get('target') != 'camera' for track in plan['tracks']):
        unused['_scene_place_travel_feet'] = 'None'
    return _specialized_source(path, {'_scene_segment_position': ('mode', modes)}, unused=unused)


def _scene_runtime_source(path, plan):
    source = path.read_text('utf-8')
    tracks = plan['tracks']
    # Keep the same diagnostic defaults when the corresponding pass cannot run.
    unused = {}
    if not plan.get('displayChanges'):
        unused['_scene_animate_displays'] = 'None'
    modes = {(track.get('motion') or {}).get('mode') for track in tracks}
    from ..resources.scene_motion import OBJECT_FLIGHT_MODES
    if modes.isdisjoint(OBJECT_FLIGHT_MODES):
        unused['_scene_measure_object_contacts'] = '[]'
    if 'drop' not in modes:
        unused['_scene_drop_landing'] = "released['position']"

    if not any(t.get('passage') for t in tracks):
        unused['_scene_gate_passages'] = 'None'
    has_movie_components = any(row.get('componentValue') is not None for row in
                               ((plan.get('movieOpening') or {}).get('subjects') or {}).values())
    if not has_movie_components and not any('signalSwitchAt' in s or 'doorOpenAt' in s or s.get('doorInitialOpen') or s.get('bookInitialOpen') for s in plan['subjects']):
        unused['_scene_animate_fixtures'] = '[]'
    if not any(track.get('faceCamera') and track['action'] == 'turn' and track.get('bodyPart') != 'head'
               for track in tracks):
        unused['_scene_apply_camera_facing'] = '[]'
    if not any(track.get('target') == 'camera' and track['action'] in ('point', 'reach') for track in tracks):
        unused['_scene_apply_camera_gestures'] = 'None'

    if not any((track.get('motion') or {}).get('mode') == 'roll' for track in tracks):
        unused['_scene_key_ball_roll'] = 'None'
    props = {scene_prop_key(subject) for subject in plan['subjects'] if subject['kind'] == 'prop'}
    if 'butterfly' not in props:
        unused['_scene_key_butterfly_wings'] = 'None'
    if 'car' not in props:
        unused['_scene_key_car_wheels'] = 'None'

    movements = {shot['camera']['movement'] for shot in plan['scenes']}
    if 'pan' not in movements:
        unused['_scene_pan_focus'] = '(points, None)'
        unused['_scene_pan_look_at'] = 'target'
    if 'orbit' not in movements and not any(
        (shot['camera'].get('directionPolicy') or {}).get('authoredViewPath') for shot in plan['scenes']
    ):
        unused['_scene_camera_azimuth'] = "setup['azimuth']"
    if 'pull' not in movements:
        unused['_scene_camera_pull'] = 'distance'
    if 'tilt' not in movements:
        unused['_scene_tilt_pose'] = 'original'
        source = _replace_source_nodes(source, [(node, 'pass') for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.If) and any(isinstance(call, ast.Call)
                and isinstance(call.func, ast.Name) and call.func.id=='_scene_tilt_pose'
                for statement in node.body if not isinstance(statement,(ast.For,ast.If,ast.While))
                for call in ast.walk(statement))])
    geometry = plan.get('spatialContext', {}).get('setGeometry', {})
    interiors = {row['id'] for row in geometry.get('areas', ()) if row['kind'] == 'interior'}
    if not geometry.get('camera'):
        source = _replace_source_nodes(source, [(node, 'pass') for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.If) and ast.unparse(node.test) in ('scenic_shot', 'visual')])
    elif not any(row['mode'] == 'environment_only' and row['area'] in interiors for row in geometry['camera']):
        source = _replace_source_nodes(source, [(node, 'pass') for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.If) and isinstance(node.test, ast.BoolOp)
            and ast.unparse(node.test.values[0]) == "scenic_shot['mode'] == 'environment_only'"])
    connected_stage = plan.get('spatialContext', {}).get('connectedStage') or {}
    if not connected_stage and not (geometry.get('walls') and interiors):
        source = _replace_source_nodes(source, [(node, 'pass') for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.If) and ast.unparse(node.test) == 'stage and (not interior)'])
    elif not connected_stage.get('connections'):
        unused['_scene_passage_follow_pose'] = 'None'
        replacements = [(node, 'pass') for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.If) and (ast.unparse(node.test) in ('destination_rooms', 'rear_track is not None')
                or isinstance(node.test, ast.BoolOp) and isinstance(node.test.op, ast.And)
                and isinstance(node.test.values[0], ast.Name)
                and node.test.values[0].id in ('has_aperture_route', 'has_connections'))]
        replacements.sort(key=lambda item: (item[0].lineno, item[0].col_offset))
        source = _replace_source_nodes(source, replacements)
    if not plan.get('spatialContext',{}).get('setGeometry',{}).get('environmentRefs'):
        source = _replace_source_nodes(source, [(node, 'pass') for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.If) and any(isinstance(value,ast.Name) and value.id=='environment_refs'
                                                for value in ast.walk(node.test))])
    if not plan.get('movieBoundary'):
        unused.update(apply_movie_opening='None', movie_boundary_frame='None')
    return _pack_runtime(_omit_runtime_calls(source, unused))


def compile_scene(plan, duration, aspect, *, job_id=None, compact_data=False, body_expressions=False,
                  motion_code="", display_changes=(), control_holds=(), pursuit_groups=(),
                  movie_boundary=False, movie_opening=None):
    plan = validate_scene(plan, duration)
    if movie_boundary:
        from .movie_continuity import movie_opening_plan
        plan['movieBoundary'] = True
        plan['movieOpening'] = movie_opening_plan(plan, movie_opening)
    if display_changes:
        plan['displayChanges'] = display_changes
    if control_holds:
        plan['controlHolds'] = control_holds
    if pursuit_groups:
        plan['pursuitGroups'] = [{key: row[key] for key in ('members', 'start', 'end')} for row in pursuit_groups]
    resources = Path(__file__).resolve().parents[1] / 'resources'
    actions = {track['action'] for track in plan['tracks']}
    modes = {(track.get('motion') or {}).get('mode') for track in plan['tracks']}
    # Physics helpers come from the cloud dependency resolver once, through the
    # remaining calls in the mode-specific sampler.
    sources = [
        _motion_source(resources / 'scene_motion.py', plan, actions, modes),
        _scene_prop_source(resources / 'scene_props.py', plan),
        _runtime_source(resources / 'scene_visibility_policy.py'),
        _interaction_source(resources / 'scene_interaction.py', actions, initial_hinge=any(
            (subject.get('doorInitialOpen') and scene_prop_key(subject) in ('door','fridge'))
            or (subject.get('bookInitialOpen') and scene_prop_key(subject) == 'book')
            for subject in plan['subjects']) or any(row.get('componentValue') is not None for row in
                ((plan.get('movieOpening') or {}).get('subjects') or {}).values()),
            has_passage=any(track.get('passage') for track in plan['tracks'])),
    ]
    if not actions.isdisjoint(ENVIRONMENT_PROP_ACTIONS):
        sources.append(_specialized_source(resources / 'scene_environment_actions.py', {
            '_scene_prepare_environment_action': ('action', actions),
        }, {'_HELD_TASKS': _HELD_TASKS}))
    if any(track['action'] in PAIR_ACTIONS + ('handshake',) and track.get('target') for track in plan['tracks']):
        sources.append(_specialized_source(resources / 'scene_pairing.py', {'_scene_pair_goals': ('action', actions)}))
    body_expressions = body_expressions and not actions.isdisjoint(EXPRESSION_ACTIONS)
    if body_expressions:
        sources.append(_runtime_source(resources / 'scene_expression.py'))
    if any(subject['kind'] in ('quadruped', 'bird') for subject in plan['subjects']):
        sources.append(_runtime_source(resources / 'scene_animals.py'))
    runtime = _scene_runtime_source(resources / 'scene_runtime.py', plan)
    if motion_code:
        sources.append(motion_code + '\n')
        runtime = re.sub(r'\bsample_track(?=\()', '_hybrid_sample', runtime)
    if movie_boundary:
        sources.append(_runtime_source(resources / 'movie_boundary.py'))
    sources.append(runtime)
    # Evidence stays on the saved contract. Blender only reads layout and mesh fields.
    geometry = plan.get('spatialContext',{}).get('setGeometry')
    if geometry is not None:
        for name,keys in (('areas',('id','kind','bounds')),
                          ('environment',('id','area','kind','shape','position','size','color','detail'))):
            if name in geometry:
                geometry[name] = [{key:row[key] for key in keys if key in row} for row in geometry[name]]
    # Scene data is always parsed as JSON; the remote tool receives reviewed Python source.
    payload = json.dumps(plan, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    imports = 'import json\n'
    argument = repr(payload)
    if compact_data:
        payload_bytes = payload.encode('utf-8')
        alternatives = []
        for strategy in (zlib.Z_DEFAULT_STRATEGY, zlib.Z_FILTERED):
            compressor = zlib.compressobj(level=9, memLevel=9, strategy=strategy)
            alternatives.append(compressor.compress(payload_bytes) + compressor.flush())
        encoded = base64.b64encode(min(alternatives, key=len)).decode('ascii')
        decoder = f'_scene_zlib.decompress(_scene_base64.b64decode({encoded!r}))'
        codec_imports = 'import base64 as _scene_base64\nimport zlib as _scene_zlib\n'
        if len(decoder) + len(codec_imports) < len(argument.encode('utf-8')):
            imports += codec_imports
            argument = decoder
    entry = ('_scene_plan=json.loads(' + argument + ')\n'
             + 'result=_jutsu_export_scene_diagnostics(build_declarative_scene(_scene_plan,'
            + repr(duration) + ',' + repr(aspect)
            + (',body_expressions=True' if body_expressions else '')
            + '),name=' + repr(diagnostics_filename(job_id)) + ')\n')
    return imports + select_runtime_dependencies(sources, entry) + entry
