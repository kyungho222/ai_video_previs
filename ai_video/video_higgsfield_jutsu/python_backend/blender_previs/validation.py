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


def validate_remote_surface(tree):
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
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
            if node.attr == 'type' and _object_type_comparison(node, parents.get(node)):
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
            elif path.startswith('bpy.'):
                forbidden |= not path.startswith(('bpy.context.', 'bpy.types.')) and path != 'bpy.context'
            if node.attr == 'context':
                forbidden |= not isinstance(parents.get(node), ast.Attribute)
            if path.startswith('bpy.context.'):
                forbidden |= path.split('.')[2] not in {'scene', 'object', 'collection', 'view_layer', 'active_object'}
        if isinstance(node, ast.Name) and node.id == 'bpy':
            forbidden |= not isinstance(parents.get(node), ast.Attribute)
        if forbidden:
            raise ValueError(f'원격 Blender 코드에서 허용되지 않는 구문 또는 접근 · {node.lineno}행 · {dotted_name(node) or type(node).__name__}')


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
