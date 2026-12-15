"""Restrict generated source to scene operations before remote submission."""
import ast
from collections import Counter
from inspect import Parameter, Signature

PRIMITIVE_OPS = frozenset({
    'primitive_cube_add', 'primitive_cylinder_add', 'primitive_uv_sphere_add',
    'primitive_ico_sphere_add', 'primitive_cone_add', 'primitive_plane_add',
    'primitive_torus_add', 'primitive_circle_add',
})
OBJECT_OPS = frozenset({'select_all', 'delete', 'mode_set', 'armature_add', 'transform_apply', 'camera_add', 'light_add'})
DATA_COLLECTIONS = frozenset({
    'objects', 'meshes', 'materials', 'cameras', 'armatures', 'curves',
    'collections', 'worlds', 'lights', 'actions',
})
DENIED = frozenset({
    'artifacts', 'open', 'eval', 'exec', 'compile', 'getattr', 'setattr', 'delattr',
    'globals', 'locals', 'vars', 'dir', 'type', 'input', 'breakpoint', 'help',
    'load', 'save', 'write', 'read', 'reload', 'save_render', 'filepath', 'filepath_raw',
    'libraries', 'driver_add', 'driver_remove', 'drivers', 'script', 'scripts',
    'window_manager', 'preferences', 'blend_data', 'rna_type', 'bl_rna', 'id_properties_ui',
    'as_pointer', 'path_resolve', 'path_from_id', 'user_remap', 'user_clear',
    'animation_data', 'fcurves', 'subclasses', 'mro', 'gi_frame', 'ag_frame', 'cr_frame', 'f_globals',
})


def dotted_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = dotted_name(node.value)
        return parent + '.' + node.attr if parent else ''
    return ''


def normalize_scene_calls(tree):
    """Resolve unambiguous shorthand paths for scene creation calls."""
    paths = {
        'bpy.ops.light_add': 'bpy.ops.object.light_add',
        'bpy.ops.light.light_add': 'bpy.ops.object.light_add',
        'bpy.ops.light.add': 'bpy.ops.object.light_add',
        'bpy.ops.camera.add': 'bpy.ops.object.camera_add',
        'bpy.ops.camera_add': 'bpy.ops.object.camera_add',
        'bpy.context.context.scene.timeline_markers.new': 'bpy.context.scene.timeline_markers.new',
        'bpy.context.context.scene.timeline_markers.clear': 'bpy.context.scene.timeline_markers.clear',
        'bpy.scene.timeline_markers.clear': 'bpy.context.scene.timeline_markers.clear',
        'bpy.scene.timeline_markers.new': 'bpy.context.scene.timeline_markers.new',
        'bpy.data.markers.new': 'bpy.context.scene.timeline_markers.new',
        'bpy.markers.new': 'bpy.context.scene.timeline_markers.new',
    }
    changed = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            path = paths.get(dotted_name(node.func))
            if path:
                node.func = ast.copy_location(ast.parse(path, mode='eval').body, node.func)
                changed = True
            if (dotted_name(node.func) == 'bpy.context.scene.timeline_markers.new'
                    and len(node.args) == 2 and not node.keywords
                    and not any(isinstance(arg, ast.Starred) for arg in node.args)):
                node.keywords.append(ast.keyword(arg='frame', value=node.args.pop()))
                changed = True
    return changed


def _object_type_comparison(node, parent):
    if not isinstance(parent, ast.Compare) or len(parent.ops) != 1:
        return False
    operator = parent.ops[0]
    right = parent.comparators[0]
    if isinstance(operator, (ast.Eq, ast.NotEq)):
        other = right if parent.left is node else parent.left
        return isinstance(other, ast.Constant) and isinstance(other.value, str)
    return (
        isinstance(operator, (ast.In, ast.NotIn)) and parent.left is node
        and isinstance(right, (ast.Tuple, ast.List, ast.Set))
        and all(isinstance(item, ast.Constant) and isinstance(item.value, str) for item in right.elts)
    )



def _light_type_writes(tree):
    """Recognize literal updates on light data created in the same straight-line block."""
    allowed = set()
    light_types = {'POINT', 'SUN', 'SPOT', 'AREA'}
    for block in ast.walk(tree):
        for statements in (getattr(block, 'body', None), getattr(block, 'orelse', None)):
            if not isinstance(statements, list) or not all(isinstance(stmt, ast.stmt) for stmt in statements):
                continue
            lights = set()
            for stmt in statements:
                if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
                    target = stmt.targets[0]
                    name = dotted_name(target)
                    value = stmt.value
                    if (isinstance(target, ast.Attribute) and target.attr == 'type'
                            and dotted_name(target.value) in lights
                            and isinstance(value, ast.Constant) and isinstance(value.value, str)
                            and value.value in light_types):
                        allowed.add(target)
                    lights.discard(name)
                    if isinstance(target, ast.Name):
                        lights.discard(name + '.data')
                    if isinstance(target, ast.Name) and isinstance(value, ast.Call):
                        factory = dotted_name(value.func)
                        if factory == 'bpy.data.lights.new':
                            lights.add(name)
                        if factory == 'bpy.data.objects.new':
                            data = next((arg.value for arg in value.keywords if arg.arg == 'object_data'),
                                        value.args[1] if len(value.args) == 2 else None)
                            if dotted_name(data) in lights:
                                lights.add(name + '.data')
                elif not isinstance(stmt, ast.Expr):
                    # Branches or indirect assignments cannot prove the identity of this data.
                    lights.clear()
    return allowed


def validate_remote_surface(tree):
    issues = []
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    light_type_writes = _light_type_writes(tree)
    for node in ast.walk(tree):
        name = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ''
        forbidden = name.startswith('_') or name in DENIED
        if isinstance(node, ast.ImportFrom) and (node.module == 'bpy' or any(a.asname for a in node.names)):
            forbidden = True
        if isinstance(node, ast.Import) and any(a.asname for a in node.names):
            forbidden = True
        if isinstance(node, (ast.ClassDef, ast.While, ast.AsyncFunctionDef, ast.Global, ast.Nonlocal)):
            forbidden = True
        if isinstance(node, ast.Attribute):
            if node.attr == 'type' and (
                    node in light_type_writes or _object_type_comparison(node, parents.get(node))):
                forbidden = False
            path = dotted_name(node)
            if path in {'bpy.ops', 'bpy.ops.mesh', 'bpy.ops.object', 'bpy.data'}:
                forbidden |= not isinstance(parents.get(node), ast.Attribute)
            elif path.startswith('bpy.ops.'):
                # A direct, argument-free poll is a context check on the same allowed operator.
                if node.attr == 'poll':
                    call = parents.get(node)
                    forbidden |= not (isinstance(call, ast.Call) and call.func is node
                                      and not call.args and not call.keywords)
                    path = path.removesuffix('.poll')
                forbidden |= not (
                    path.removeprefix('bpy.ops.mesh.') in PRIMITIVE_OPS
                    or path.removeprefix('bpy.ops.object.') in OBJECT_OPS
                )
            elif path.startswith('bpy.data.'):
                forbidden |= path.split('.')[2] not in DATA_COLLECTIONS
            elif path == 'bpy.types':
                attr = parents.get(node)
                call = parents.get(attr)
                forbidden |= not (
                    dotted_name(attr) == 'bpy.types.Material' and isinstance(call, ast.Call)
                    and dotted_name(call.func) == 'isinstance' and len(call.args) == 2
                    and call.args[1] is attr and not call.keywords
                )
            elif path.startswith('bpy.'):
                forbidden |= not path.startswith(('bpy.context.', 'bpy.types.')) and path != 'bpy.context'
            if node.attr == 'context':
                forbidden |= not isinstance(parents.get(node), ast.Attribute)
            if path.startswith('bpy.context.'):
                forbidden |= path.split('.')[2] not in {'scene', 'object', 'collection', 'view_layer', 'active_object'}
        if isinstance(node, ast.Name) and node.id == 'bpy':
            forbidden |= not isinstance(parents.get(node), ast.Attribute)
        if forbidden:
            issues.append(f'원격 Blender 코드에서 허용되지 않는 구문 또는 접근 · {node.lineno}행 · {dotted_name(node) or type(node).__name__}')
    if issues:
        raise ValueError('\n'.join(dict.fromkeys(issues)))


INVALID_FUNCTION_CALL = 'Blender 설계 코드의 함수 호출 인자 불일치'
_LEXICAL_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda,
                   ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _scope_nodes(statements):
    stack = list(reversed(statements))
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            # An assignment expression in a comprehension can bind in the enclosing scope.
            yield from (child.target for child in ast.walk(node) if isinstance(child, ast.NamedExpr))
        if not isinstance(node, _LEXICAL_SCOPES):
            stack.extend(reversed(list(ast.iter_child_nodes(node))))



def _assigned_operator_objects(body):
    """Find directly captured operator results without inferring arbitrary aliases."""
    for previous, statement in zip(body, body[1:]):
        if not (isinstance(previous, ast.Expr) and isinstance(previous.value, ast.Call)
                and isinstance(statement, ast.Assign) and len(statement.targets) == 1
                and isinstance(statement.targets[0], ast.Name)
                and dotted_name(statement.value) in {'bpy.context.active_object', 'bpy.context.object'}):
            continue
        yield statement, dotted_name(previous.value.func)


def preserve_primitive_meshes(tree):
    """Keep a visible primitive when a local placeholder would erase its geometry."""
    changed = False
    for scope in (node for node in ast.walk(tree) if isinstance(node, (ast.Module, ast.FunctionDef))):
        captures = {id(statement) for statement, operator in _assigned_operator_objects(scope.body)
                    if operator.removeprefix('bpy.ops.mesh.') in PRIMITIVE_OPS - {'primitive_circle_add'}}
        primitives, meshes = set(), set()
        for index, statement in enumerate(scope.body):
            if not isinstance(statement, ast.Assign) or len(statement.targets) != 1:
                rebound = {node.id for node in _scope_nodes([statement])
                           if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del))}
                primitives.difference_update(rebound)
                meshes.difference_update(rebound)
                continue
            target, value = statement.targets[0], statement.value
            if isinstance(target, ast.Name):
                primitives.discard(target.id)
                meshes.discard(target.id)
                if id(statement) in captures:
                    primitives.add(target.id)
                if isinstance(value, ast.Call) and dotted_name(value.func) == 'bpy.data.meshes.new':
                    meshes.add(target.id)
            elif (isinstance(target, ast.Attribute) and target.attr == 'data'
                  and isinstance(target.value, ast.Name) and target.value.id in primitives
                  and isinstance(value, ast.Name) and value.id in meshes):
                # Keep deliberate replacements that contain faces or wire geometry.
                guard = ast.parse(
                    f'if {value.id}.edges or {value.id}.polygons or not {target.value.id}.data.polygons:\n'
                    '    pass'
                ).body[0]
                guard.body = [statement]
                scope.body[index] = ast.copy_location(guard, statement)
                changed = True
    return changed



def preserve_pose_bindings(tree):
    """Keep rigid bone children attached during character grouping and activate Euler-only poses."""
    changed = False
    for scope in (node for node in ast.walk(tree) if isinstance(node, (ast.Module, ast.FunctionDef))):
        nodes = list(_scope_nodes(scope.body))
        writes = Counter(n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store))
        roots = set()
        pose_bindings = {}
        euler_writes = set()
        explicit_rotation = set()
        for node in nodes:
            if not isinstance(node, ast.Assign) or len(node.targets) != 1:
                continue
            target = node.targets[0]
            value = node.value
            if (isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name)
                    and isinstance(target.slice, ast.Constant) and target.slice.value == 'previs_character'
                    and isinstance(value, ast.Constant) and value.value is True):
                roots.add(target.value.id)
            if (isinstance(target, ast.Name) and isinstance(value, ast.Subscript)
                    and dotted_name(value.value).endswith('.pose.bones') and writes[target.id] == 1):
                pose_bindings[target.id] = node
            attr = target.value if isinstance(target, ast.Subscript) else target
            if isinstance(attr, ast.Attribute) and isinstance(attr.value, ast.Name):
                if attr.attr == 'rotation_euler':
                    euler_writes.add(attr.value.id)
                elif attr.attr in ('rotation_mode', 'rotation_quaternion', 'rotation_axis_angle'):
                    explicit_rotation.add(attr.value.id)

        # Insert only at unambiguous bindings. Explicit mode and mixed-channel animation stay authored.
        modes = {pose_bindings[name]: name for name in euler_writes - explicit_rotation if name in pose_bindings}
        for block in [scope, *nodes]:
            if block is not scope and isinstance(block, _LEXICAL_SCOPES):
                continue
            for field in ('body', 'orelse'):
                body = getattr(block, field, None)
                if not isinstance(body, list):
                    continue
                for index in range(len(body) - 1, -1, -1):
                    stmt = body[index]
                    if not isinstance(stmt, ast.Assign) or len(stmt.targets) != 1:
                        continue
                    if stmt in modes:
                        name = modes[stmt]
                        body.insert(index + 1, ast.parse(f"{name}.rotation_mode = 'XYZ'").body[0])
                        changed = True
                    target = stmt.targets[0]
                    if (isinstance(target, ast.Attribute) and target.attr == 'parent'
                            and isinstance(target.value, ast.Name) and isinstance(stmt.value, ast.Name)
                            and stmt.value.id in roots and writes[stmt.value.id] == 1):
                        # A root groups the rig and loose objects. Bone children already inherit it via the rig.
                        test = ast.parse(f"{target.value.id}.parent_type != 'BONE'", mode='eval').body
                        body[index] = ast.If(test=test, body=[stmt], orelse=[])
                        changed = True
    return changed


def preserve_bone_midpoint_placement(tree):
    """Keep a new primitive at its explicit rest-endpoint midpoint when bone parenting it."""
    changed = False
    for scope in (node for node in ast.walk(tree)
                  if isinstance(node, (ast.Module, ast.FunctionDef, ast.For, ast.If))):
        for capture, operator in _assigned_operator_objects(scope.body):
            if operator.removeprefix('bpy.ops.mesh.') not in PRIMITIVE_OPS:
                continue
            name = capture.targets[0].id
            index = scope.body.index(capture)
            assignments = {}
            for statement in scope.body[index + 1:]:
                if not (isinstance(statement, ast.Assign) and len(statement.targets) == 1
                        and isinstance(statement.targets[0], ast.Attribute)
                        and dotted_name(statement.targets[0].value) == name):
                    break
                assignments[statement.targets[0].attr] = statement
            keys = ('location', 'parent', 'parent_type', 'parent_bone')
            if any(key not in assignments for key in keys):
                continue
            location, parent, parent_type, bone = [assignments[key] for key in keys]
            if not (isinstance(parent_type.value, ast.Constant) and parent_type.value.value == 'BONE'
                    and isinstance(location.value, ast.Tuple) and len(location.value.elts) == 3):
                continue
            # A tuple of three endpoint averages describes an already placed primitive.
            endpoints = []
            for axis, coordinate in enumerate(location.value.elts):
                if not (isinstance(coordinate, ast.BinOp) and isinstance(coordinate.op, ast.Div)
                        and isinstance(coordinate.right, ast.Constant) and coordinate.right.value == 2
                        and isinstance(coordinate.left, ast.BinOp) and isinstance(coordinate.left.op, ast.Add)):
                    break
                pair = (coordinate.left.left, coordinate.left.right)
                if not all(isinstance(item, ast.Subscript) and isinstance(item.value, ast.Name)
                           and isinstance(item.slice, ast.Constant) and item.slice.value == axis for item in pair):
                    break
                endpoints.append(tuple(item.value.id for item in pair))
            if len(endpoints) != 3 or len(set(endpoints)) != 1:
                continue
            start, end = scope.body.index(parent), scope.body.index(bone)
            if not (scope.body.index(location) < start < scope.body.index(parent_type) < end):
                continue
            before = ast.parse(
                f'bpy.context.view_layer.update()\n{name}.matrix_world.copy()'
            ).body[:1]
            # Preserve the world transform on the object during the intervening parent assignments.
            key = 'previsBindWorldMatrix'
            if any(isinstance(node, ast.Name) and node.id == key for node in ast.walk(scope)):
                continue
            before = ast.parse(
                f'bpy.context.view_layer.update()\n{key} = {name}.matrix_world.copy()'
            ).body
            after = ast.parse(
                f'bpy.context.view_layer.update()\n{name}.matrix_world = {key}'
            ).body
            scope.body[end + 1:end + 1] = after
            scope.body[start:start] = before
            changed = True
    return changed


def bind_unassigned_camera_cuts(tree):
    """Connect a complete, unbound START/CUT sequence to its declared cameras."""
    marker_path = 'bpy.context.scene.timeline_markers'
    camera_path = 'bpy.context.scene.camera'
    changed = False
    for scope in (node for node in ast.walk(tree) if isinstance(node, (ast.Module, ast.FunctionDef))):
        nodes = list(_scope_nodes(scope.body))
        # Leave scripts with named camera bindings, dynamic marker creation or indirect setup alone.
        if any(isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store)
               and node.attr == 'camera' and dotted_name(node) != camera_path for node in nodes):
            continue
        cameras = [stmt.targets[0].id for stmt, operator in _assigned_operator_objects(scope.body)
                   if operator == 'bpy.ops.object.camera_add']
        camera_calls = [node for node in nodes if isinstance(node, ast.Call)
                        and dotted_name(node.func) in {'bpy.ops.object.camera_add', 'bpy.data.cameras.new'}]
        active = [dotted_name(stmt.value) for stmt in scope.body if isinstance(stmt, ast.Assign)
                  and any(dotted_name(target) == camera_path for target in stmt.targets)]
        if (len(cameras) < 2 or len(set(cameras)) != len(cameras)
                or len(camera_calls) != len(cameras) or active != [cameras[0]]):
            continue
        markers = []
        marker_calls = []
        for node in nodes:
            if not isinstance(node, ast.Call) or dotted_name(node.func) != marker_path + '.new':
                continue
            name = node.args[0] if len(node.args) == 1 else None
            frame = node.keywords[0].value if len(node.keywords) == 1 and node.keywords[0].arg == 'frame' else None
            if isinstance(name, ast.Constant) and isinstance(name.value, str) and name.value.startswith('CHECK:'):
                continue
            if not (isinstance(name, ast.Constant) and isinstance(name.value, str)
                    and isinstance(frame, ast.Constant) and type(frame.value) is int
                    and (name.value == 'START' or name.value.startswith('CUT_'))):
                markers = []
                break
            if not any(isinstance(stmt, ast.Expr) and stmt.value is node
                       or isinstance(stmt, ast.Assign) and stmt.value is node for stmt in scope.body):
                markers = []
                break
            markers.append((frame.value, name.value))
            marker_calls.append(node)
        frames = [frame for frame, _ in markers]
        names = [name for _, name in markers]
        if (len(markers) != len(cameras) or markers[0] != (1, 'START')
                or frames != sorted(set(frames)) or len(set(names)) != len(names)
                or any(not name.startswith('CUT_') for name in names[1:])):
            continue
        insertion = next(index for index, stmt in enumerate(scope.body) if isinstance(stmt, ast.Assign)
                         and any(dotted_name(target) == camera_path for target in stmt.targets))
        # All names must already exist before the opening camera is set.
        if any(node.lineno > scope.body[insertion].lineno for node in (*camera_calls, *marker_calls)):
            continue
        bindings = [ast.parse(f'{marker_path}[{name!r}].camera = {camera}').body[0]
                    for name, camera in zip(names, cameras)]
        scope.body[insertion:insertion] = bindings
        changed = True
    return changed


def normalize_material_factories(tree):
    """Reuse a Material passed to a simple material factory's color parameter."""
    changed = False
    for definition in [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)]:
        nodes = list(_scope_nodes(definition.body))
        returns = [node for node in nodes if isinstance(node, ast.Return)]
        if len(returns) != 1 or definition.body[-1] is not returns[0]:
            continue
        returned = returns[0].value
        if not isinstance(returned, ast.Name):
            continue
        creators = [stmt for stmt in definition.body if isinstance(stmt, ast.Assign)
                    and len(stmt.targets) == 1 and dotted_name(stmt.targets[0]) == returned.id
                    and isinstance(stmt.value, ast.Call)
                    and dotted_name(stmt.value.func) == 'bpy.data.materials.new']
        if len(creators) != 1:
            continue
        parameters = {arg.arg for arg in (*definition.args.posonlyargs, *definition.args.args,
                                          *definition.args.kwonlyargs)}
        colors = set()
        for stmt in nodes:
            if not isinstance(stmt, ast.Assign) or not isinstance(stmt.value, ast.Name):
                continue
            for target in stmt.targets:
                if dotted_name(target) == returned.id + '.diffuse_color' or (
                    isinstance(target, ast.Attribute) and target.attr == 'default_value'
                    and isinstance(target.value, ast.Subscript)
                    and isinstance(target.value.slice, ast.Constant)
                    and target.value.slice.value == 'Base Color'
                ):
                    colors.add(stmt.value.id)
        if len(colors) != 1 or not colors <= parameters:
            continue
        color = colors.pop()
        guard = ast.parse(f'if isinstance({color}, bpy.types.Material):\n    return {color}').body[0]
        definition.body.insert(definition.body.index(creators[0]), guard)
        changed = True
    return changed


def _signature(args):
    positional = args.posonlyargs + args.args
    required_count = len(positional) - len(args.defaults)
    parameters = [
        Parameter(arg.arg, Parameter.POSITIONAL_ONLY if index < len(args.posonlyargs)
                  else Parameter.POSITIONAL_OR_KEYWORD,
                  default=Parameter.empty if index < required_count else None)
        for index, arg in enumerate(positional)
    ]
    if args.vararg:
        parameters.append(Parameter(args.vararg.arg, Parameter.VAR_POSITIONAL))
    parameters.extend(
        Parameter(arg.arg, Parameter.KEYWORD_ONLY, default=Parameter.empty if default is None else None)
        for arg, default in zip(args.kwonlyargs, args.kw_defaults, strict=True)
    )
    if args.kwarg:
        parameters.append(Parameter(args.kwarg.arg, Parameter.VAR_KEYWORD))
    return Signature(parameters)


def validate_function_calls(tree):
    """Bind explicit calls to unique, undecorated functions defined in the same scope."""
    issues = []
    scopes = [tree, *(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef))]
    for scope in scopes:
        definitions = {node.name: node for node in scope.body
                       if isinstance(node, ast.FunctionDef) and not node.decorator_list}
        if not definitions:
            continue
        nodes = list(_scope_nodes(scope.body))
        bindings = Counter()
        for node in nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                bindings[node.name] += 1
            elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                bindings[node.id] += 1
            elif isinstance(node, ast.alias):
                bindings[node.asname or node.name.split('.')[0]] += 1
            elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
                bindings[node.name] += 1
            elif isinstance(node, ast.MatchMapping) and node.rest:
                bindings[node.rest] += 1
        if bindings['*']:
            continue
        signatures = {name: (definition, _signature(definition.args))
                      for name, definition in definitions.items() if bindings[name] == 1}
        for node in nodes:
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                continue
            entry = signatures.get(node.func.id)
            if not entry or any(isinstance(arg, ast.Starred) for arg in node.args):
                continue
            definition, signature = entry
            if node.lineno <= definition.end_lineno or any(keyword.arg is None for keyword in node.keywords):
                continue
            try:
                signature.bind(*[None] * len(node.args), **{keyword.arg: None for keyword in node.keywords})
            except TypeError as error:
                issues.append(f'{node.func.id}{signature} · 호출 {node.lineno}행 · 정의 {definition.lineno}행 · {error}')
    if issues:
        raise ValueError(f'{INVALID_FUNCTION_CALL} · ' + ' / '.join(issues[:5]))
