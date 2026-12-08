"""Compile validated scene data with packaged, reviewed Blender code only."""
import ast
import io
import json
import re
import tokenize
from functools import lru_cache
from pathlib import Path
from ..resources.scene_motion import ENVIRONMENT_PROP_ACTIONS
from ..resources.scene_props import scene_prop_key
from ..scene_contract import EXPRESSION_ACTIONS, PAIR_ACTIONS, validate_scene


def diagnostics_filename(job_id=None):
    if job_id is None:
        return 'previs-diagnostics.json'
    suffix = str(job_id).rsplit('-', 1)[-1]
    if not re.fullmatch(r'[A-Za-z0-9_]{1,64}', suffix):
        raise ValueError('진단 파일에 사용할 작업 ID가 올바르지 않습니다.')
    return 'previs-diagnostics-' + suffix + '.json'


@lru_cache(maxsize=24)
def _pack_runtime(source):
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


def _scene_prop_source(path, plan):
    source = path.read_text('utf-8')
    keys = {scene_prop_key(subject.get('label')) for subject in plan['subjects']}
    tree = ast.parse(source)
    # Preserve geometry read directly by catalog helpers or by another definition.
    keys.update(('display','monitor','blackboard'))
    keys.update(node.slice.value for node in ast.walk(tree)
                if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name)
                and node.value.id == 'CATALOG' and isinstance(node.slice, ast.Constant)
                and isinstance(node.slice.value, str))
    offsets = [0]
    for line in source.encode('utf-8').splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line))
    spans = []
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
        for key, value in zip(table.keys, table.values):
            if key.value in keys:
                continue
            # Retain aliases and ordering for the same label resolution. Geometry
            # for additional prop types is selected by the subject labels above.
            geometry = value.elts[1]
            start = offsets[geometry.lineno - 1] + geometry.col_offset
            end = offsets[geometry.end_lineno - 1] + geometry.end_col_offset
            spans.append((start, end))
    encoded = source.encode('utf-8')
    for start, end in sorted(spans, reverse=True):
        encoded = encoded[:start] + b'[]' + encoded[end:]
    return _pack_runtime(encoded.decode('utf-8'))


def compile_scene(plan, duration, aspect, *, job_id=None, _expression_preview=False):
    plan = validate_scene(plan, duration)
    resources = Path(__file__).resolve().parents[1] / 'resources'
    files = ['scene_motion.py', 'scene_props.py', 'scene_visibility_policy.py', 'scene_interaction.py']
    if any(track['action'] in ENVIRONMENT_PROP_ACTIONS for track in plan['tracks']):
        files.append('scene_environment_actions.py')
    if any(track['action'] in PAIR_ACTIONS + ('handshake',) and track.get('target') for track in plan['tracks']):
        files.append('scene_pairing.py')
    expression_preview = _expression_preview and any(track['action'] in EXPRESSION_ACTIONS for track in plan['tracks'])
    if expression_preview:
        files.append('scene_expression.py')
    files.append('scene_runtime.py')
    source = '\n'.join(_scene_prop_source(resources/name, plan) if name=='scene_props.py'
                       else _runtime_source(resources/name) for name in files)
    # repr(JSON) is a Python literal: labels and descriptions can never become source.
    return ('import json\n' + source + '\n_scene_plan=json.loads('
            + repr(json.dumps(plan, ensure_ascii=False, allow_nan=False, separators=(',', ':'))) + ')\n'
            + 'result=_jutsu_export_scene_diagnostics(build_declarative_scene(_scene_plan,'
            + repr(duration) + ',' + repr(aspect)
            + (',expression_preview=True' if expression_preview else '')
            + '),name=' + repr(diagnostics_filename(job_id)) + ')\n')
