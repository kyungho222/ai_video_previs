"""Bind final cast appearance to the prepared execution contract."""


def bind_execution_assets(job, design):
    if job.get('previsAssetBindingVersion'):
        from ..assets.asset_object_bindings import resolve_scene_asset_bindings
        from ..assets.character_direction import previs_asset_appearance
        from ..scene.scene_contract import validate_scene
        story = job.get('scenePrompt') or job.get('request', '')
        from ..movie_production import project_asset_bindings
        saved = project_asset_bindings(job.get('movieProductionContext'), design['subjects'], job.get('previsAssetBindings', ()))
        bindings, issues = resolve_scene_asset_bindings(job.get('previsCharacterAssets', ()), design['subjects'],
                                                        saved=saved, match_labels=False,
                                                        request=story, auto_assign_cast=True,
                                                        role_order=[row['id'] for row in
                                                                    job.get('objectRegistry', {}).get('objects', [])])
        job['previsAssetBindings'] = bindings
        job.setdefault('previsCastingReport', []).extend(issues)
        cast_bindings = [row for row in bindings if row['purpose'] == 'cast']
        design = validate_scene(previs_asset_appearance(design, story, cast_bindings), job['duration'])
    elif job.get('previsCharacterAssets'):
        from ..assets.character_direction import previs_asset_appearance, previs_character_cast
        from ..scene.scene_contract import validate_scene
        story = job.get('scenePrompt') or job.get('request', '')
        planned = {row['assetId']: row['objectId'] for row in job.get('previsAssetBindings', [])}
        assets = [{**asset, 'sourceObjectId': planned[asset['id']]} if asset['id'] in planned else asset
                  for asset in job['previsCharacterAssets']]
        bindings, report = previs_character_cast(assets, design['subjects'], story)
        design = validate_scene(previs_asset_appearance(design, story, bindings), job['duration'])
        job['previsAssetBindings'] = bindings
        job['previsCastingReport'] = report
        emit('log', '[previs-casting] 에셋 변경 · 연결 ' + str(len(bindings)) + '개')
    return design
