"""Dependency-selected native scene programs and bounded functional stages."""
import ast
from copy import deepcopy
import hashlib
import json
from pathlib import Path

LIMIT = 256 * 1024
NATIVE_HEADER = '# PREVIS_NATIVE_SELECTED_V1\n'
from ai_video.video_higgsfield_jutsu.python_backend.shared.paths import RESOURCE_ROOT as RESOURCES
LIBRARIES = ('cloud_prelude.py', 'motion_library.py', 'object_motion.py', 'camera_reference.py',
             'camera_orientation.py', 'stage_motion.py', 'camera_scale.py', 'vehicle_motion.py',
             'dog_mirror.py', 'scene_motion.py', 'road_motion.py', 'road_geometry.py',
             'actor_object_motion.py', 'actor_navigation.py', 'actor_action_audit.py',
             'scene_props.py', 'scene_visibility_policy.py', 'spatial_motion.py', 'relationship_motion.py', 'overlap_motion.py', 'scene_runtime.py')
STATE_KEYS = ('plan', 'overlap_recovery', 'rigs', 'created_positions', 'interaction_issues', 'interaction_metrics', 'action_evidence',
              'object_metrics', 'ownership_transitions', 'last_owners', 'applied_actions', 'people_scales',
              'motion_start', 'motion_end', 'samples', 'camera_recovery', 'facing_diagnostics', 'spatial_issues', 'spatial_previous')


def _bound(node):
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {node.name}
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return {a.asname or a.name.split('.')[0] for a in node.names}
    if isinstance(node, (ast.Assign, ast.AnnAssign)):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        return {n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)}
    return set()


def _references(node, available):
    names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    # Several helpers deliberately use globals().get('helper_name').
    names.update(n.value for n in ast.walk(node) if isinstance(n, ast.Constant)
                 and isinstance(n.value, str) and n.value in available)
    return names & available


def select_dependencies(source, entry):
    """Transitive closure of reviewed definitions, imports, aliases and constants."""
    nodes = ast.parse(source).body
    bindings = {}
    for index, node in enumerate(nodes):
        for name in _bound(node):
            bindings[name] = index
    available = set(bindings)
    wanted = _references(ast.parse(entry), available)
    selected = set()
    while wanted:
        name = wanted.pop()
        index = bindings[name]
        if index in selected:
            continue
        selected.add(index)
        wanted.update(_references(nodes[index], available))
    return '\n\n'.join(ast.unparse(nodes[i]) for i in sorted(selected)) + '\n'


class _SceneFeatures(ast.NodeTransformer):
    """Fold provably absent features; unknown tests keep every branch intact."""
    def __init__(self, plan):
        self.plan = plan
        self.kinds = {s['kind'] for s in plan['subjects']}

    def visit_Compare(self, node):
        node = self.generic_visit(node)
        left = node.left
        if (len(node.ops) == len(node.comparators) == 1 and isinstance(left, ast.Subscript)
                and isinstance(left.value, ast.Name) and left.value.id in ('s', 'subject')
                and isinstance(left.slice, ast.Constant) and left.slice.value == 'kind'):
            try:
                value = ast.literal_eval(node.comparators[0])
            except (ValueError, TypeError):
                return node
            op = node.ops[0]
            possible = {value} if isinstance(op, ast.Eq) and isinstance(value, str) else set(value) if isinstance(op, ast.In) and isinstance(value, (list, tuple, set)) else None
            if possible is not None and not self.kinds & possible:
                return ast.copy_location(ast.Constant(False), node)
        return node

    def visit_Call(self, node):
        node = self.generic_visit(node)
        fn = node.func
        if (isinstance(fn, ast.Attribute) and fn.attr == 'get' and isinstance(fn.value, ast.Name)
                and len(node.args) == 1 and isinstance(node.args[0], ast.Constant)):
            key = node.args[0].value
            if fn.value.id == 'plan' and key in ('interactionEvents', 'actionExpectations') and not self.plan.get(key):
                return ast.copy_location(ast.Constant(None), node)
            if (fn.value.id in ('s', 'subject') and key in ('roadPath', 'vehiclePath', 'heldBy')
                    and not any(s.get(key) for s in self.plan['subjects'])):
                return ast.copy_location(ast.Constant(None), node)
        # Evaluate only pure plan predicates in reviewed library code, never user code.
        if (isinstance(fn, ast.Name) and fn.id == 'any' and len(node.args) == 1
                and isinstance(node.args[0], ast.GeneratorExp)):
            gen = node.args[0]
            names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
            bound = {n.id for c in gen.generators for n in ast.walk(c.target) if isinstance(n, ast.Name)}
            calls = [n for n in ast.walk(gen) if isinstance(n, ast.Call)]
            safe_calls = all(isinstance(c.func, ast.Attribute) and c.func.attr == 'get'
                             and isinstance(c.func.value, ast.Name) and c.func.value.id in bound for c in calls)
            if names <= bound | {'plan', 'any'} and safe_calls:
                try:
                    value = eval(compile(ast.Expression(node), '<reviewed-feature-predicate>', 'eval'),
                                 {'__builtins__': {}, 'any': any, 'plan': self.plan})
                    return ast.copy_location(ast.Constant(value), node)
                except (KeyError, TypeError, ValueError, NameError):
                    pass
        return node

    def visit_BoolOp(self, node):
        node = self.generic_visit(node)
        constants = [v for v in node.values if isinstance(v, ast.Constant)]
        if isinstance(node.op, ast.And) and any(not v.value for v in constants):
            return ast.copy_location(ast.Constant(False), node)
        if isinstance(node.op, ast.Or) and any(v.value for v in constants):
            return ast.copy_location(ast.Constant(True), node)
        if len(constants) == len(node.values):
            return ast.copy_location(ast.Constant(all(v.value for v in constants) if isinstance(node.op, ast.And) else any(v.value for v in constants)), node)
        return node

    def visit_If(self, node):
        node = self.generic_visit(node)
        if isinstance(node.test, ast.Constant):
            return node.body if node.test.value else node.orelse
        node.body = node.body or [ast.Pass()]
        return node

    def visit_For(self, node):
        node = self.generic_visit(node)
        node.body = node.body or [ast.Pass()]
        return node

    def visit_IfExp(self, node):
        node = self.generic_visit(node)
        return (node.body if node.test.value else node.orelse) if isinstance(node.test, ast.Constant) else node


class _BlenderCompatibility(ast.NodeTransformer):
    def visit_Attribute(self, node):
        node = self.generic_visit(node)
        if node.attr == 'fcurves' and isinstance(node.ctx, ast.Load):
            return ast.copy_location(ast.Call(func=ast.Name(id='_jutsu_action_curves',ctx=ast.Load()), args=[node.value],keywords=[]), node)
        if (node.attr in ('color','use_nodes','node_tree') and isinstance(node.value, ast.Attribute)
                and node.value.attr == 'world'):
            node.value = ast.Call(func=ast.Name(id='_jutsu_world',ctx=ast.Load()),args=[node.value.value],keywords=[])
        return node


def runtime_dependency_fingerprint():
    """Version actual owned resource/validator bytes, not a manual version label."""
    backend=Path(__file__).resolve().parents[2]
    files=[RESOURCES/n for n in LIBRARIES]+[Path(__file__),
        backend/'contracts/requirement_ledger.py',backend/'previs/planning/execution_requirements.py',
        backend/'contracts/scene_contract.py',backend/'contracts/canonical_scene.py',
        backend/'previs/planning/scene_state.py',backend/'previs/planning/relationship_adapter.py']
    digest=hashlib.sha256()
    for path in files:
        digest.update(path.name.encode());digest.update(path.read_bytes())
    return digest.hexdigest()


def compile_native_program(plan, duration, aspect, *, extra_entry=''):
    from ai_video.video_higgsfield_jutsu.python_backend.contracts.scene_contract import validate_scene
    plan = validate_scene(plan, duration)
    source = '\n'.join((RESOURCES / n).read_text('utf-8') for n in LIBRARIES)
    source += '\n' + Path(__file__).with_name('scene_result_transport.py').read_text('utf-8')
    tree = _SceneFeatures(plan).visit(ast.parse(source))
    tree = _BlenderCompatibility().visit(tree)
    source = ast.unparse(ast.fix_missing_locations(tree))
    driver = ('_scene_plan=json.loads(' + repr(json.dumps(plan, ensure_ascii=False, allow_nan=False)) + ')\n'
              + 'result=pack_scene_result(build_declarative_scene(_scene_plan,' + repr(duration) + ',' + repr(aspect) + '))\n')
    library = select_dependencies(source, 'import json\n' + driver + '\n' + extra_entry)
    library = 'import json\n' + library
    code = NATIVE_HEADER + '_previs_runtime_fingerprint='+repr(runtime_dependency_fingerprint())+'\n'+ library + '\n' + driver
    compile(code, '<native-scene>', 'exec')
    return {'code':code, 'library':library, 'runtimeFingerprint':runtime_dependency_fingerprint(), 'plan':deepcopy(plan), 'duration':duration, 'aspect':aspect,
            'capabilities': {'kinds':sorted({s['kind'] for s in plan['subjects']}),
                'interactionEvents':bool(plan.get('interactionEvents')),
                'roads':any(s.get('roadPath') for s in plan['subjects']),
                'actions':sorted({t['action'] for t in plan['tracks']}),
                'cameraModes':sorted({s['camera']['movement'] for s in plan['scenes']})},
            'definitions':sorted(n.name for n in ast.parse(library).body if isinstance(n, (ast.FunctionDef, ast.ClassDef)))}


def _functional_phases(library):
    body = next(n for n in ast.parse(library).body if isinstance(n, ast.FunctionDef) and n.name == 'build_declarative_scene').body
    def assignment(name, call=None):
        return next(i for i,n in enumerate(body) if isinstance(n, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == name for t in n.targets)
                    and (call is None or isinstance(n.value, ast.Call) and isinstance(n.value.func, ast.Name) and n.value.func.id == call))
    motion = next(i for i,n in enumerate(body) if isinstance(n, ast.For) and isinstance(n.target, ast.Name) and n.target.id == 'frame')
    camera = assignment('samples', '_scene_build_camera')
    validation = assignment('visibility', 'previs_validate_visibility')
    world = next(n for n in body if isinstance(n, ast.FunctionDef) and n.name == 'world_positions')
    prefix = 'import bpy\nfrom mathutils import Vector\nscene=bpy.context.scene\n' + ast.unparse(world) + '\n'
    cuts = [0, motion, camera, validation, len(body)]
    result = []
    for name,a,b in zip(('objects','motion','camera','validation'), cuts, cuts[1:]):
        statements = deepcopy(body[a:b])
        for i,n in enumerate(statements):
            if isinstance(n, ast.Return):
                statements[i] = ast.Assign(targets=[ast.Name(id='_phase_result', ctx=ast.Store())], value=n.value)
        code = prefix + ast.unparse(ast.fix_missing_locations(ast.Module(body=statements, type_ignores=[]))) + '\n'
        compile(code, '<scene-phase-'+name+'>', 'exec')
        result.append((name, code))
    return result


def program_from_compiled_code(code, plan, duration, aspect):
    nodes = ast.parse(code).body
    driver = next(i for i,n in enumerate(nodes) if isinstance(n, ast.Assign)
                  and any(isinstance(t,ast.Name) and t.id == '_scene_plan' for t in n.targets))
    library = ast.unparse(ast.Module(body=nodes[:driver],type_ignores=[])) + '\n'
    return {'code':code,'library':library,'runtimeFingerprint':next((n.value.value for n in nodes if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='_previs_runtime_fingerprint' for t in n.targets) and isinstance(n.value,ast.Constant)),None),'plan':deepcopy(plan),'duration':duration,'aspect':aspect,
            'definitions':sorted(n.name for n in nodes[:driver] if isinstance(n,(ast.FunctionDef,ast.ClassDef))),
            'capabilities':{'kinds':sorted({s['kind'] for s in plan['subjects']}),
                'interactionEvents':bool(plan.get('interactionEvents')),
                'roads':any(s.get('roadPath') for s in plan['subjects']),
                'actions':sorted({t['action'] for t in plan['tracks']}),
                'cameraModes':sorted({s['camera']['movement'] for s in plan['scenes']})}}


def _install_code(name, text, digest):
    return ('import bpy, hashlib\n_t=' + repr(text) + '\n'
            'if hashlib.sha256(_t.encode("utf-8")).hexdigest()!=' + repr(digest) + ': raise ValueError("Stage source checksum mismatch")\n'
            '_b=bpy.data.texts.get(' + repr(name) + ') or bpy.data.texts.new(' + repr(name) + ')\n'
            '_b.use_fake_user=True\n_b.clear()\n_b.write(_t)\nresult={"installed":' + repr(name) + ',"sha256":' + repr(digest) + '}\n')


def plan_remote_program(program, *, limit=LIMIT):
    """All emitted strings are checked before any remote mutation is submitted."""
    if type(limit) is not int or not 4096 <= limit <= LIMIT:
        raise ValueError('Invalid native Python byte limit')
    code = program['code']
    if len(code.encode('utf-8')) <= limit:
        return {'mode':'single', 'runtimeFingerprint':program.get('runtimeFingerprint'), 'fingerprint':hashlib.sha256(code.encode()).hexdigest(),
                'capabilities':program['capabilities'], 'definitions':program.get('definitions',[]),
                'steps':[{'phase':'scene', 'code':code, 'bytes':len(code.encode('utf-8'))}]}
    phases = _functional_phases(program['library'])
    data = json.dumps({'plan':program['plan'], 'duration':program['duration'], 'aspect':program['aspect']},
                      ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    program['dataJson'] = data
    digest = hashlib.sha256((program['library'] + data + repr(phases)).encode('utf-8')).hexdigest()
    prefix = 'PX_' + digest[:20]
    steps, libraries, data_names = [], [], []

    def install(phase, text, label):
        name = prefix + '_' + label
        sha = hashlib.sha256(text.encode('utf-8')).hexdigest()
        wire = _install_code(name, text, sha)
        if len(wire.encode('utf-8')) > limit:
            raise ValueError('A functional dependency cannot fit the Python limit; no feature was omitted: ' + label)
        steps.append({'phase':phase, 'code':wire, 'bytes':len(wire.encode('utf-8')), 'sha256':sha, 'textName':name,
                      'data':text} if phase == 'data' else {'phase':phase, 'code':wire, 'bytes':len(wire.encode('utf-8')), 'sha256':sha})
        steps[-1]['textName'] = name
        return {'name':name, 'sha256':sha}

    # Split at AST definition/import/constant boundaries, not arbitrary source bytes.
    blocks = [ast.unparse(n) + '\n' for n in ast.parse(program['library']).body
              if not (isinstance(n,ast.FunctionDef) and n.name == 'build_declarative_scene')]
    group = ''
    for block in blocks:
        if group and len(_install_code(prefix+'_L9999', group+block, '0'*64).encode('utf-8')) > limit:
            libraries.append(install('library', group, 'L'+str(len(libraries))))
            group = ''
        group += block
    if group:
        libraries.append(install('library', group, 'L'+str(len(libraries))))
    # Scene data is UTF-8 text, split at character boundaries and checked after quoting.
    offset = 0
    while offset < len(data):
        length = min(len(data)-offset, max(1, (limit-2048)//4))
        piece = data[offset:offset+length]
        # repr may escape non-printing Unicode into six/eight ASCII bytes.
        while len(_install_code(prefix+'_D9999',piece,'0'*64).encode('utf-8')) > limit and length > 1:
            length = max(1,length//2)
            piece = data[offset:offset+length]
        data_names.append(install('data', piece, 'D'+str(len(data_names))))
        offset += length
    phase_names = []
    for name, text in phases:
        phase_names.append(install('phase_code', text, 'F'+name))
    manifest = {'version':1, 'fingerprint':digest, 'prefix':prefix, 'libraries':libraries,
                'data':data_names, 'phases':dict(zip((n for n,_ in phases), phase_names)),
                'stateKeys':list(STATE_KEYS)}
    # A fixed loader is small; full definitions and data are durable Blender texts.
    loader = (RESOURCES / 'scene_stage_runtime.py').read_text('utf-8')
    for index,(name, _) in enumerate(phases):
        wire = loader + '\nresult=run_previs_stage(' + repr(manifest) + ',' + repr(name) + ',' + str(index) + ')\n'
        if len(wire.encode('utf-8')) > limit:
            raise ValueError('Scene stage loader exceeds UTF-8 limit; no feature was omitted')
        compile(wire, '<remote-stage>', 'exec')
        steps.append({'phase':name, 'code':wire, 'bytes':len(wire.encode('utf-8'))})
    return {'mode':'staged', 'runtimeFingerprint':program.get('runtimeFingerprint'), 'fingerprint':digest, 'manifest':manifest,
            'capabilities':program['capabilities'], 'definitions':program.get('definitions',[]), 'steps':steps}
