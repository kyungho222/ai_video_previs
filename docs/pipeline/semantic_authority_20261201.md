# 의미 설계·Python 실행 규격·에셋 권한 분리 · 2026-12-01

## 실제 적용

신규 직접 프리비즈 요청도 기존 의미 중심 PLAN_SCHEMA로 설계한다. 기존 시나리오가 있으면 다시 설계하지 않는다. 공통 어댑터가 그 의미 설계를 기존 실행 계약으로 컴파일하며 Blender 실행과 최종 영상 준비는 기존 기능을 사용한다. 신규 서비스·별도 실행 엔진은 추가하지 않았다.

### 의미 설계

- 신규 직접 요청: 의미 설계 1회→Python 실행 변환 0회. 사전 안전 검사와 선택적인 결과 영상 검사는 별도 단계이며 이 횟수에 포함하지 않는다.
- 저장 의미 설계: 그대로 재사용하며 변환 목적 AI 재호출 없음. 원문 수정의 핵심 의미가 불명확할 때만 기존 공통 부분 보완 정책을 사용한다.
- 신규 모델에는 객체·최초 상태·행동·관계·카메라 의도·대사만 요청한다. 좌표·크기·시간 수치·렌즈·프레임별 실행 데이터는 요구하지 않는다.
- 기존 공급사가 실행 JSON을 반환하더라도 그 응답을 기존 어댑터로 처리한다. 두 번째 설계 호출은 하지 않는다. 이전 저장 작업의 수정 경로와 기존 실행 계약도 유지한다.
- 누락되거나 null인 부가 배열·카메라·최초 상태는 Python 기본값으로 완성한다. 객체 ID·유형·핵심 행동·발언 주체를 누락한 경우 임의로 만들지 않는다. 기존 type/description 의미 표현과 구조화된 stateChanges도 받는다. 원본과 정규화 감사는 구분한다.
- AI의 inferred 물리·탑승·소유 관계를 필수 물리 제약으로 승격하지 않는다. 원래 관계 의미는 최종 모델 전달 항목에 남긴다. explicit 표기도 사용자 원문 검증을 대체하지 않는다.

### 공통 기능 조합 및 검증

기존 scene_contract.ACTIONS/action_channel, 크기 카탈로그, 상태 상속, 관계 어댑터, 시간 배분, 실제 경계 기반 카메라 보정을 재사용한다. 실행Capabilities 보고서에 구성 요소·실제 행동 채널·위임 세부사항·실행/의도/품질 검증 범위를 기록한다. 이 사전 보고서는 실제 실행 통과로 표기하지 않는다.

실행 필수 조건과 원문 요구사항, 표현 품질은 기존 검증·부분 복구 경로를 이용한다. 위임과 미구현 항목은 정상 구현으로 집계하지 않는다. 기존 stabilizationMetrics로 후보 보존·실행 충족·복구·추가 호출을 구분하며 아직 측정하지 않은 전체 생성 성공률을 제시하지 않는다.

### 에셋 권한 및 재사용

- 배역 연결과 외형 분석은 별도 데이터다. 등록된 에셋 ID와 sourceObjectId 연결이 우선하며 AI의 assetRefs는 미확정 후보로만 기록한다. 미등록 ID는 별도 이슈로 보존한다.
- 확정된 캐릭터의 sourceObjectIds와 entityId를 후속 AI 응답이 변경하면 복원한다. 새 에셋과 확정 에셋이 한 엔티티로 잘못 합쳐지면 연결별로 분리하고 기존 Blender 프레임 측정으로 재검증한다.
- 매핑 키에 실제 파일 내용 해시를 포함해 같은 ID의 파일이 변경됐을 때 오래된 연결을 재사용하지 않는다. 내용 근거가 없는 과거 연결을 새 이미지에 무조건 이식하지 않는다. 기존 작업의 원본 매핑 기록은 삭제하지 않는다.
- 외형 분석은 기존 AssetObjectBindings 저장 모듈의 별도 캐시 테이블을 이용한다. 이미지 내용·crop·분석 정책을 키로 하고 배역·에셋 ID·프레임 좌표는 저장하지 않는다. 같은 이미지가 다른 역할·업로드 ID로 등장해도 외형 분석만 재사용한다.
- 같은 요청에 동일 이미지가 여러 번 들어오면 한 번만 분석한다. 변경된 이미지나 crop은 재사용하지 않는다. 확신이 부족하거나 실패한 외형 분석은 전역 ready 캐시로 저장하지 않는다.
- 기존 작업 안의 이전 외형 fingerprint도 실제 이미지 해시·ID·라벨·crop이 일치하면 재분석 없이 새 키로 이어받는다. 캐시 읽기/쓰기 장애가 영상 생성 자체의 실패 원인이 되지 않도록 한다.
- 외형 분석 텍스트는 참조 정보이며 등록된 이미지와 서버 배역 연결을 대체하지 않는다.

### 유지한 정책과 한계

최초 시작 이미지만 장면 참조로 전달하는 정책, 동일 공간에서 카메라 변경 시 상태 상속, 원문 대사 보존, 세부 표현의 영상 모델 위임을 유지했다. 중간 이미지 전달은 추가하지 않았다. 지원하지 않는 핵심 의미를 보존할 수 없는 경우 성공으로 표시하지 않는다. 기존 구형 실행 수정 요청의 호환 경로는 남겨 두었고 모든 과거 설계를 일괄 재작성하지 않는다.

## 검증

직접 요청 경로의 고정 지시문+스키마 문자 수: 13,259→5,070(약 62% 감소, 기존 기본 정책 포함). 전체 요청 또는 실제 과금 토큰 감소율을 측정한 값은 아니다.

- 신규 회귀 12건: 직접 의미 설계→컴파일, 부가 필드 복원, 추론 관계 분리, 위임 보고, 기존 구조화 표현/null 호환, 에셋 변경 검출, 외형 캐시 재사용/변경 무효화, 잘못 합쳐진 배역 분리, 확정 ID 복원, 미등록 에셋, 기존 외형 캐시 이행.
- 관련 호환 회귀 47건 통과 후 추가 검사 진행.
- 직접 요청 분기의 모델 응답을 고정한 로컬 테스트에서 의미 설계 요청 1회·실행 변환 추가 AI 0회를 확인했다. 실제 생성 AI를 호출한 품질 평가가 아니다.
- 실제 로컬 Blender: 10초 16:9 남녀 패널·자료·펜·테이블 총 6객체, 240프레임의 중첩·공간·가림·행동·카메라 검증 통과. MP4 렌더링과 유료 최종 영상 생성은 실행하지 않았다.
- 실제 적용본 전체 회귀: 1,082건 통과·기존 실패 2건(52.93초). 기존 공통 기본 정책을 포함한 최종 코드로 전체 회귀를 다시 확인했다. 이전부터 실패하던 에셋 매핑 오류 메시지 부가 필드 테스트와 공통 영상 지시문 길이 테스트 2건은 이번 범위 밖이다.

## 수정 파일 절대 경로

- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scenario/production_plan.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_pipeline.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/common_scene_adapter.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/assets/asset_object_bindings.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/assets/source_asset_identity.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/assets/spatial_guides.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/video/preparation/video_preparation.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/previs/test_scene_direction.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/previs/test_semantic_authority.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/assets/test_asset_authority.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/docs/pipeline/semantic_authority_20261201.md`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/assets/test_source_asset_identity.py`

## 로컬 반영 확인

최종 로컬 서버 PID 26844. /health 정상, 콘솔 HTTP 200, Higgsfield connected 확인. 운영 서버 배포는 수행하지 않았다.
