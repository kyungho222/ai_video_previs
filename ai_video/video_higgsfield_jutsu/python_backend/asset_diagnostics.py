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


def log_asset_event(stage, *, job_id=None, **details):
    event={'stage':stage,'jobId':job_id,**details}
    logger = logging.getLogger('uvicorn.error')
    logger.debug('[asset-diagnostics] %s', json.dumps(event, ensure_ascii=False))

    def emit(message, *, warning=False):
        # Asset labels and model errors may contain physical newlines or long JSON.
        message = ' '.join(str(message).split())
        if len(message) > 300:
            message = message[:297] + '...'
        log = logger.warning if warning else logger.info
        log('[작업 %s] [에셋] %s', ' '.join(str(job_id or '-').split())[:80], message)

    if stage == 'guide_inputs':
        counts = Counter(a.get('role') for a in details.get('assets', []))
        names = {'background': '배경', 'character': '캐릭터', 'object': '사물', 'audio': '음원'}
        summary = ' · '.join(f'{names.get(role, role or "미지정")} {count}개'
                             for role, count in counts.items())
        emit(f'준비 · 총 {details.get("originalAssetCount", 0)}개 · {summary}')
    elif stage == 'cache':
        decision = details.get('decision')
        if decision == 'new':
            emit('캐시 미사용 · 새로 처리')
        elif decision == 'mismatch_rejected':
            emit('캐시 불일치 · 기존 결과 재사용 불가', warning=True)
        else:
            emit(f'캐시 · {decision} · 에셋 재사용 {bool(details.get("reusedAssetParts"))}'
                 f' · 매핑 재사용 {bool(details.get("reusedMapping"))}')
    elif stage == 'sheet_analysis':
        if details.get('status') == 'declared_single':
            emit(f'캐릭터 처리 · 이미지당 1명 · 분류 AI 호출 {details.get("aiCalls", 0)}회')
        else:
            emit(f'캐릭터 시트 분석 · {details.get("attempt", "-")}차 · {details.get("status", "-")}')
        if details.get('error'):
            emit(f'분류 오류 · {str(details["error"]).split("{")[0]}', warning=True)
    elif stage == 'asset_parts':
        emit(f'원본 {details.get("originalAssetCount", 0)}개 · 매핑 대상 {details.get("mappingAssetCount", 0)}개')
        if details.get('invalidSourceIndices'):
            emit(f'잘못된 원본 번호 · {details["invalidSourceIndices"]}', warning=True)
    elif stage == 'mapping_attempt':
        expected = set(details.get('expectedAssetIndices', []))
        received = set(details.get('receivedAssetIndices', []))
        missing = details.get('missingAssetIndices', [])
        duplicates = details.get('duplicateAssetIndices', [])
        unexpected = details.get('unexpectedAssetIndices', [])
        failed = bool(details.get('error') or details.get('fieldIssues') or missing or duplicates or unexpected)
        emit(f'매핑 {details.get("attempt", "-")}차 {"조건 미달" if failed else "완료"}'
             f' · {len(expected & received)}/{len(expected)}개 · 누락 {len(missing)} · 중복 {len(duplicates)}',
             warning=failed)
        for label, values in [('누락', missing), ('중복', duplicates), ('미등록', unexpected)]:
            if values:
                emit(f'{label} · {values}', warning=True)
        if details.get('error'):
            emit(f'오류 · {str(details["error"]).split("{")[0]}', warning=True)
        elif details.get('fieldIssues'):
            emit(f'필드 오류 · {len(details["fieldIssues"])}건 · 상세 DEBUG 로그 확인', warning=True)
        if not failed:
            for entity in details.get('entities', []):
                emit(f'매핑 역할 · 에셋 {entity.get("assetIndices", [])} · {entity.get("label") or "역할 미지정"}')
    return event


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
        rawReturnedAssetIndices=returned,entities=rows,error=record.get('issue'),fieldIssues=record.get('fieldIssues',[]))
