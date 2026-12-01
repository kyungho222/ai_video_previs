"""Evidence-only reference recovery before normalization and spatial calculations."""
from copy import deepcopy

from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.environment_support_adapter import repair_environment_supports


def _rows(value):
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def _definitions(scene):
    yield 'object', scene.get('subjects', [])
    for name in ('spatialPlan', 'motionGraph'):
        graph = scene.get(name)
        if isinstance(graph, dict):
            yield name + '.environment', graph.get('environments', [])
            yield name + '.path', graph.get('paths', [])


def _references(scene):
    """Visit schema-owned reference fields only; never replace IDs inside prose."""
    def fields(row, keys, path, scope='object'):
        for key in keys:
            if row.get(key) is not None:
                if key in ('target', 'faceTarget') and row[key] == 'camera':
                    continue
                if isinstance(row[key], dict) and row[key].get('type') == 'object':
                    yield row[key], 'id', path + '.' + key + '.id', scope
                else:
                    yield row, key, path + '.' + key, scope

    for i, subject in enumerate(_rows(scene.get('subjects'))):
        yield from fields(subject, ('heldBy', 'roadSupport'), f'subjects[{i}]')
    for name in ('relations', 'tracks', 'interactionEvents', 'actionExpectations', 'requirements', 'executionRequirements'):
        for i, row in enumerate(_rows(scene.get(name))):
            yield from fields(row, ('subject', 'target', 'faceTarget', 'recipient', 'object'), f'{name}[{i}]')
            for key in ('actors', 'subjects'):
                values = row.get(key)
                if isinstance(values, list):
                    for j in range(len(values)):
                        yield values, j, f'{name}[{i}].{key}[{j}]', 'object'
    for name in ('beats', 'scenes'):
        for i, beat in enumerate(_rows(scene.get(name))):
            for j, action in enumerate(_rows(beat.get('actions'))):
                yield from fields(action, ('subject', 'target', 'faceTarget', 'recipient'), f'{name}[{i}].actions[{j}]')
            camera = beat.get('camera')
            if isinstance(camera, dict) and isinstance(camera.get('focus'), list):
                for j in range(len(camera['focus'])):
                    yield camera['focus'], j, f'{name}[{i}].camera.focus[{j}]', 'object'
    for name in ('spatialPlan', 'motionGraph'):
        graph = scene.get(name)
        if not isinstance(graph, dict):
            continue
        for i, env in enumerate(_rows(graph.get('environments'))):
            yield from fields(env, ('objectId',), f'{name}.environments[{i}]')
        for i, path in enumerate(_rows(graph.get('paths'))):
            yield from fields(path, ('environmentId',), f'{name}.paths[{i}]', name + '.environment')
        for i, motion in enumerate(_rows(graph.get('motions'))):
            yield from fields(motion, ('objectId',), f'{name}.motions[{i}]')
            yield from fields(motion, ('pathId',), f'{name}.motions[{i}]', name + '.path')


def repair_scene_references(design, *, source=None):
    """Exact identity -> explicit source definition -> bounded support proxy.

    Source is the caller's current design, never implicitly a historical scene.
    Missing people, ambiguous identities and unknown topology remain unresolved.
    """
    value = deepcopy(design)
    report = dict(changes=[], unresolved=[], deferredExpressions=[], aiCalls=0)
    if not isinstance(value, dict):
        return value, report
    # Remove only broken, unused graph scaffolding. Valid environments and
    # anything referenced by motion still require ordinary integrity recovery.
    object_ids={row.get('id') for row in _rows(value.get('subjects'))}
    source_ids={row.get('id') for row in _rows((source or {}).get('subjects'))} if isinstance(source,dict) else set()
    for name in ('spatialPlan','motionGraph'):
        graph=value.get(name)
        if not isinstance(graph,dict):continue
        used_paths={row.get('pathId') for row in _rows(graph.get('motions'))}
        environments=_rows(graph.get('environments'));environment_ids={row.get('id') for row in environments}
        paths=[]
        for index,row in enumerate(_rows(graph.get('paths'))):
            if row.get('id') not in used_paths and row.get('environmentId') not in environment_ids and not row.get('points'):
                report['changes'].append(dict(path=f'{name}.paths[{index}]',before=deepcopy(row),after=None,reason='unused_invalid_path'))
            else:paths.append(row)
        used_envs={row.get('environmentId') for row in paths}
        kept=[]
        for index,row in enumerate(environments):
            if row.get('id') not in used_envs and row.get('objectId') not in object_ids|source_ids and not any(key in row for key in ('kind','surfaceZ','width','centerlines')):
                report['changes'].append(dict(path=f'{name}.environments[{index}]',before=deepcopy(row),after=None,reason='unused_invalid_environment'))
            else:kept.append(row)
        if 'paths' in graph:graph['paths']=paths
        if 'environments' in graph:graph['environments']=kept
    definitions = {}
    aliases = {}
    source_objects = {}

    def register(scope, row):
        ident = row.get('id')
        if not isinstance(ident, str) or not ident:
            return
        definitions.setdefault(scope, {}).setdefault(ident, []).append(row)
        for key in ('aliases', 'assetId', 'sourceId'):
            tokens = row.get(key) if key == 'aliases' else [row.get(key)]
            for token in tokens if isinstance(tokens, list) else []:
                if isinstance(token, str) and token:
                    aliases.setdefault((scope, token), set()).add(ident)

    for scope, rows in _definitions(value):
        for row in _rows(rows):
            register(scope, row)
    if isinstance(source, dict):
        for row in _rows(source.get('subjects')):
            ident = row.get('id')
            if isinstance(ident, str):
                source_objects.setdefault(ident, []).append(row)
                for key in ('aliases', 'assetId', 'sourceId'):
                    tokens = row.get(key) if key == 'aliases' else [row.get(key)]
                    for token in tokens if isinstance(tokens, list) else []:
                        if isinstance(token, str) and token:
                            aliases.setdefault(('object', token), set()).add(ident)

    def resolve(row, key, path, scope):
        token = row[key]
        if not isinstance(token, str) or not token:
            return
        if token in definitions.get(scope, {}):
            return
        matches = aliases.get((scope, token), set())
        after = next(iter(matches)) if len(matches) == 1 else token
        if len(matches) == 1 and after in definitions.get(scope, {}):
            row[key] = after
            report['changes'].append(dict(path=path, before=token, after=after, reason='explicit_identity_reference'))
            return
        sources = source_objects.get(after, []) if scope == 'object' and len(matches) <= 1 else []
        if len(sources) == 1 and len(value.get('subjects', [])) < 24:
            original = sources[0]
            required = ('id', 'label', 'kind', 'shape', 'color', 'size', 'position', 'yaw')
            if all(k in original for k in required):
                restored = deepcopy(original)
                value.setdefault('subjects', []).append(restored)
                register('object', restored)
                report['changes'].append(dict(path=path, before=None, after=deepcopy(restored), reason='restore_source_object'))
                if token != after:
                    row[key] = after
                    report['changes'].append(dict(path=path, before=token, after=after, reason='explicit_identity_reference'))

    # A restored source object may reference another object (heldBy/roadSupport).
    for _ in range(25):
        count = len(value.get('subjects', []))
        for row, key, path, scope in list(_references(value)):
            resolve(row, key, path, scope)
        if len(value.get('subjects', [])) == count:
            break

    # Consume alias sidecars only after indexing; strict scene schemas stay intact.
    for scope, rows in _definitions(value):
        for row in _rows(rows):
            for key in ('aliases', 'assetId', 'sourceId'):
                if key in row:
                    report['changes'].append(dict(path=scope + '.' + str(row.get('id')) + '.' + key,
                                                  before=row.pop(key), after=None, reason='identity_sidecar_consumed'))
    spatial = value.get('spatialPlan')
    original_environments = {r.get('id'): deepcopy(r) for r in _rows(spatial.get('environments') if isinstance(spatial, dict) else None)
                             if isinstance(r.get('id'), str)}
    value, supports = repair_environment_supports(value)
    report['changes'].extend(supports['changes'])
    report['unresolved'].extend(supports['unresolved'])
    for change in supports['changes']:
        before, after = change['before'], change['after']
        # Do not alias a valid car to its new support in the self-support case.
        if isinstance(before, str) and before not in definitions.get('object', {}):
            for row, key, path, scope in list(_references(value)):
                if scope == 'object' and row[key] == before:
                    row[key] = after
                    report['changes'].append(dict(path=path, before=before, after=after, reason='environment_proxy_reference'))
        report['deferredExpressions'].append(dict(objectId=after, originalObjectId=before,
            environmentId=change['environmentId'], representation='minimal_support',
            originalEnvironment=original_environments.get(change['environmentId']),
            executionConfirmed=False, status='deferred_to_video_model',
            instruction='Keep the original environment identity and event relations; reconstruct its appearance from the scene request and assets.'))
    objects={r.get('id'):r for r in _rows(value.get('subjects'))}
    for index,child in enumerate(_rows(value.get('subjects'))):
        owner=objects.get(child.get('heldBy'))
        if not owner or owner['id']==child.get('id') or owner.get('kind') in ('human','person','quadruped','bird'):continue
        # Preserve the existing reciprocal-owner recovery, which runs next.
        if child.get('kind') in ('human','person') and owner.get('heldBy')==child.get('id'):continue
        attachment=next((r for r in _rows(value.get('relations'))
            if r.get('subject')==child.get('id') and r.get('target')==owner['id']
            and r.get('kind') in ('attached_to','parented_to','moves_with','inside')),None)
        path=f'subjects[{index}].heldBy'
        if attachment:
            before=child['heldBy'];child['heldBy']=None
            report['changes'].append(dict(path=path,before=before,after=None,reason='nonhand_attachment_uses_declared_relation'))
        else:
            report['unresolved'].append(dict(path=path,reference=owner['id'],namespace='object',
                reason='reference_type_mismatch',expected='actor owner or explicitly declared attachment',actual=owner.get('kind')))

    current = {scope: {r.get('id') for r in _rows(rows) if isinstance(r.get('id'), str)}
               for scope, rows in _definitions(value)}
    for row, key, path, scope in _references(value):
        token = row[key]
        if not isinstance(token, str) or token not in current.get(scope, set()):
            matches = aliases.get((scope, token), set()) if isinstance(token, str) else set()
            issue = dict(path=path, reference=deepcopy(token), namespace=scope,
                reason='ambiguous_reference' if len(matches) > 1 else 'missing_reference')
            if issue not in report['unresolved']:
                report['unresolved'].append(issue)
    return value, report


def require_scene_references(report):
    if report['unresolved']:
        from ai_video.video_higgsfield_jutsu.python_backend.contracts.scene_contract import SceneValidationError
        error = SceneValidationError([dict(path=i.get('path', 'spatialPlan'),
            message=i['reason'] + ': ' + str(i.get('reference', i.get('objectId')))) for i in report['unresolved']])
        error.reference_recovery = deepcopy(report)
        raise error
