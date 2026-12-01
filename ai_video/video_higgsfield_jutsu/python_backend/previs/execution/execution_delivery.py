"""Shared native execution binding for video-reference and image/text delivery."""
from pathlib import Path
from copy import deepcopy
from ai_video.video_higgsfield_jutsu.python_backend.contracts.execution_contract import (
    build_execution_contract,
    bind_execution_assets,
    execution_prompt,
)
from ai_video.video_higgsfield_jutsu.python_backend.shared.video_errors import PromptLengthError


async def prepare_execution_mapping(analyze_builder, reference, assets, directory, scene, metadata, save, check_owner, *, parts=None):
    from ai_video.video_higgsfield_jutsu.python_backend.assets.spatial_guides import sample_frames
    from ai_video.video_higgsfield_jutsu.python_backend.assets.layout_mapping_geometry import source_layout_geometry
    from ai_video.video_higgsfield_jutsu.python_backend.assets.source_asset_identity import ensure_source_identities
    from ai_video.video_higgsfield_jutsu.python_backend.assets.analysis_sheet import create_analysis_sheets
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=True)
    bundle=metadata.setdefault('executionMapping',{})
    bundle.setdefault('assetParts',deepcopy(parts) if parts is not None else [dict(sourceIndex=i) for i in range(1,len(assets)+1)])
    await ensure_source_identities(analyze_builder.analyze,assets,bundle,save,check_owner)
    if not bundle.get('mapping'):
        frames=sample_frames(reference,directory,1,'first_frame')
        sheets,refs=create_analysis_sheets(assets,directory/'analysis',max_sheets=3)
        await analyze_builder.repair_mapping(bundle,'Bind registered asset identities to evaluated execution objects.',
            [],assets,frames,None,save,check_owner,analysis_sheets=sheets,sheet_refs=refs,
            layout_geometry=source_layout_geometry(scene))
    return bundle


def finalize_execution_direction(contract,bundle,assets,cast,output_duration):
    bound=bind_execution_assets(contract,bundle,assets,cast)
    bound['outputDuration']=output_duration
    return bound,execution_prompt(bound,output_duration)


def seal_execution_prompt(base, execution_text, limit):
    text=base+('\n\n'+execution_text if execution_text else '')
    if len(text)>limit:raise PromptLengthError('확정 실행 연출을 포함한 최종 입력이 모델 한도를 초과합니다.')
    return text
