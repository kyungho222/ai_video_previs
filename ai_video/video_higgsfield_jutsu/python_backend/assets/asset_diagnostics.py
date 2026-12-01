"""Small structured asset logs without image data, URLs or request credentials."""
from collections import Counter
from copy import deepcopy
import json
import logging
import re
from pathlib import Path


def asset_rows(assets):
    return [{'index':i, 'assetId':a.get('id') or a.get('assetId'), 'role':a.get('role'),
             'name':a.get('name') or Path(str(a.get('path',''))).name,
             'label':a.get('label',''), 'sourceIndex':a.get('sourceIndex',i),
             **({'characterLayout':a.get('characterLayout','single')} if a.get('role')=='character' else {}),
             **({'analysisStatus':a['analysisStatus'],'analysisReason':a.get('analysisReason')} if 'analysisStatus' in a else {}),
             **({'sourceCrop':deepcopy(a['bbox'])} if 'bbox' in a else {})}
            for i,a in enumerate(assets,1)]


def mapping_detail(bundle, assets=()):
    """Existing detail viewer projection; raw responses and wire schema stay distinct."""
    if not bundle:return {}
    return {'registeredAssets':[{**r,'originalImageUrl':'/api/video/assets/'+r['assetId']}
                               if r.get('assetId') else r for r in asset_rows(assets)],
            'sourceAppearance':deepcopy(bundle.get('sourceAssetIdentities',{})),
            'roleBindings':deepcopy(bundle.get('assetObjectBindings',[])),
            'executionObjects':deepcopy(bundle.get('executionObjects',[])),
            'layoutFrames':deepcopy(bundle.get('layoutGeometry',[])),
            'attempts':[{k:deepcopy(a.get(k)) for k in ('attempt','requestPayload','mappingCandidates',
                'rawCandidate','candidate','sourceObjectIdAdjustments','layoutGeometry','fieldIssues','issue')}
                for a in bundle.get('mappingAttempts',[])],
            'finalMapping':deepcopy(bundle.get('mapping')),
            'linkValidation':deepcopy(bundle.get('assetBindingStatus',[])),
            'visibilityValidation':deepcopy(bundle.get('layoutGeometryReport',{})),
            'inventoryValidation':deepcopy(bundle.get('assetMappingInventory',[])),
            'inputBudget':deepcopy(bundle.get('mappingInputBudget'))}


def log_asset_event(stage, *, job_id=None, **details):
    event={'stage':stage,'jobId':job_id,**details}
    logger = logging.getLogger('uvicorn.error')
    if logger.isEnabledFor(logging.DEBUG):
        logger.debug('[asset-diagnostics] %s', json.dumps(event, ensure_ascii=False))
    prefix = f'[작업 {_line(job_id or "미지정")}] [에셋] '

    def emit(message, warning=False):
        (logger.warning if warning else logger.info)('%s%s', prefix, _line(message))

    if stage == 'guide_inputs':
        emit(f'입력 확인 · 에셋 {details.get("originalAssetCount", 0)}개')
        for asset in details.get('assets', []):
            role = {'background':'배경', 'environment':'환경', 'character':'캐릭터',
                    'object':'사물', 'audio':'음원'}.get(asset.get('role'), asset.get('role') or '미지정')
            emit(f'에셋 {asset.get("index")} · {role} · {asset.get("name") or "이름 없음"}')
    elif stage == 'cache':
        decision = details.get('decision')
        status = {'new':'신규', 'reused':'재사용', 'mismatch_rejected':'입력 불일치'}.get(decision, decision)
        emit(f'저장 결과 확인 · {status} · 매핑 재사용 {"예" if details.get("reusedMapping") else "아니오"}',
             warning=decision == 'mismatch_rejected')
    elif stage == 'sheet_analysis':
        status = details.get('status')
        status = {'declared_single':'이미지당 1명 적용', 'completed':'완료'}.get(status, status or '분석')
        emit(f'캐릭터 해석 · {status} · AI 호출 {details.get("aiCalls") or 0}회',
             warning=bool(details.get('error')))
    elif stage == 'asset_parts':
        emit(f'매핑 에셋 준비 · {details.get("originalAssetCount", 0)}개 → {details.get("mappingAssetCount", 0)}개')
        if details.get('invalidSourceIndices'):
            emit(f'원본 번호 오류 · {details["invalidSourceIndices"]}', warning=True)
    elif stage == 'mapping_inputs':
        emit(f'매핑 시작 · 에셋 {details.get("mappingAssetCount", 0)}개 · 기준 프레임 {len(details.get("layoutIndices") or [])}개')
    elif stage == 'mapping_attempt':
        error = details.get('error')
        expected = details.get('expectedAssetIndices') or []
        received = details.get('receivedAssetIndices') or []
        emit(f'매핑 {details.get("attempt")}차 · {"실패" if error else "완료"} · 확인 {len(set(received) & set(expected))}/{len(expected)}개',
             warning=bool(error))
        for key, label in (('missingAssetIndices','누락'), ('duplicateAssetIndices','중복'),
                           ('unexpectedAssetIndices','등록 외 번호')):
            if details.get(key):
                emit(f'{label} · {details[key]}', warning=True)
        if not error:
            for entity in details.get('entities', []):
                emit(f'연결 · 에셋 {entity.get("assetIndices") or []} · 객체 {entity.get("sourceObjectIds") or "미확정"}')
    else:
        emit(f'단계 · {stage}')
    if details.get('error'):
        # Coverage JSON duplicates the explicit missing/duplicate lines above.
        emit(f'오류 · {_line(details["error"]).split("{")[0].strip()}', warning=True)
    for issue in details.get('fieldIssues') or []:
        extra=(' · 원본 '+_line(issue['value']) if 'value' in issue else '')
        if 'expected' in issue:extra+=' · 허용 '+_line(issue['expected'])
        emit(f'필드 오류 · {issue.get("path", "미지정")} · {issue.get("message", "")}{extra}', warning=True)
    for correction in details.get('identityCorrections') or []:
        emit(f'연결 보정 · 에셋 {correction.get("assetIndices")} · {correction.get("before")} → {correction.get("after")} · 유일한 대응 확인')
    for conflict in details.get('identityConflicts') or []:
        emit(f'연결 미확정 · 에셋 {conflict.get("assetIndices")} · 선택 {conflict.get("layoutEntityKey")} · 후보 {conflict.get("candidateKeys")} · {conflict.get("repairStatus")}',warning=True)
    return event


def _line(value):
    """Keep model/file supplied text on one bounded physical log line."""
    return ' '.join(str(value).split())[:300]


def log_mapping_attempt(bundle, record, assets):
    candidate=record.get('candidate')
    entities=candidate.get('entities',[]) if isinstance(candidate,dict) else []
    entities=entities if isinstance(entities,list) else []
    rows=[{k:deepcopy(e.get(k)) for k in ('id','label','assetIndices','sourceObjectIds','confidence')}
          for e in entities if isinstance(e,dict)]
    received=[i for e in rows if isinstance(e.get('assetIndices'),list)
              for i in e['assetIndices'] if type(i) is int]
    refs=candidate.get('environmentReferences',[]) if isinstance(candidate,dict) else []
    refs=refs if isinstance(refs,list) else []
    received.extend(r['assetIndex'] for r in refs if isinstance(r,dict) and type(r.get('assetIndex')) is int)
    counts=Counter(received)
    raw=record.get('rawCandidate')
    raw_entities=raw.get('entities',[]) if isinstance(raw,dict) else []
    raw_entities=raw_entities if isinstance(raw_entities,list) else []
    returned=[i for e in raw_entities if isinstance(e,dict) and isinstance(e.get('assetIndices'),list)
              for i in e['assetIndices'] if type(i) is int]
    slots=raw.get('assetMappings',{}) if isinstance(raw,dict) else {}
    slot_keys=list(slots) if isinstance(slots,dict) else []
    if isinstance(slots,dict):
        returned.extend(int(key.split('_')[1]) for key in slots
                        if isinstance(key,str) and re.fullmatch(r'asset_[1-9][0-9]*',key))
    return log_asset_event('mapping_attempt',job_id=bundle.get('jobId'),attempt=record.get('attempt'),
        mode=record.get('mode'),targetAssetIndices=record.get('targetAssetIndices',[]),
        requiredAssetKeys=record.get('requiredAssetKeys',[]),returnedAssetKeys=slot_keys,
        expectedAssetIndices=list(range(1,len(assets)+1)),receivedAssetIndices=received,
        missingAssetIndices=sorted(set(range(1,len(assets)+1))-set(received)),
        duplicateAssetIndices=sorted(i for i,n in counts.items() if n>1),
        unexpectedAssetIndices=sorted(i for i in counts if not 1<=i<=len(assets)),
        rawReturnedAssetIndices=returned,entities=rows,error=record.get('issue'),fieldIssues=record.get('fieldIssues',[]),
        coordinateAdjustments=record.get('coordinateAdjustments',[]),
        sourceIdentity=record.get('sourceIdentity',{}),
        identityCorrections=record.get('identityCorrections',[]),identityConflicts=record.get('identityConflicts',[]))
