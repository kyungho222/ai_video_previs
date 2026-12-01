# 실제 실행 경로 감사 및 중복 구조 정리

기준: 2026-12-01, 로컬 `ai_video_service_previs`. 운영 서버와 레지스트리는 조사하지 않았다. 외부 모델·인증·원격 렌더·영상 공급사 호출은 통합 시험에서 모의 처리했다. 로컬 Blender 계산은 실제 실행했다. 새로운 유료 영상 생성이나 생성 영상의 육안 품질 검증은 수행하지 않았다.

## 결론

같은 문제가 반복된 원인은 단순히 AI의 부정확한 반환이 아니다. 보정 결과의 저장 주체, 구형 재개 조건, 프롬프트 정보 중복, 기본값을 적용하는 위치가 서로 달랐다. 파일이나 함수가 존재하는 것과 실제 진입점에 연결된 것은 달랐다.

이번에는 기존 경로에서 재현한 결함만 수정했다. 새로운 어댑터·서비스·AI 호출을 추가하지 않았다. 전체 오류 해결 또는 모든 사용자 의도 충족을 선언하지 않는다. 아래 미해결 항목은 실제로 남아 있다.

## 조사 범위와 증거 수준

- 백엔드 Python 174개 파일의 AST, 정의 1,199개와 조사 대상 호출 569개를 목록화했다. 이는 함수 전체를 동적으로 실행했다는 의미가 아니다.
- 앱 조립, 모델 게이트웨이, 인증, 프론트의 실제 요청 코드, 저장된 작업과 아카이브, 오류 로그를 함께 확인했다.
- 실행 근거는 `pipeline.designSource`, `semanticConversion`, `runtimeValidation`, `requiredExecutionValidation`, `outputAdapter`, `preparationCheckpoint`, `ai_usage`를 사용했다.
- 최근 영상 실패 5건은 공급사 제출 전 입력 준비 오류였다. 원본 프리비즈 3개·에셋 조합 3개가 섞여 있어 동일 요청을 5번 중복 실행했다고 판단하지 않았다.
- 원본 응답의 signed URL, 인증 정보, 로컬 에셋 경로를 공개 보고서에 복사하지 않았다. 회귀 fixture에는 재현에 필요한 입력과 측정 데이터만 보관했다.
- 파일별 호출·정의 목록과 판정 메타데이터는 `execution_audit_inventory_20261201.json`에 기록했다. 단순 참조 검색에서 발견되지 않는 Blender 동적 실행 문자열을 미사용 코드로 단정하지 않았다.

## 실제 실행 경로

### 앱과 프론트

`service_app.create_app` → `api.router.create_api_router` → `Service`와 시나리오·프리비즈·영상·History·미디어·인증 라우터.

`public/previs-console01.html`은 `shortform.js`, `previs-console.js`, `usage-history.js` 등을 로드한다. HTML만 바꾸거나 다른 배포용 HTML을 바꾸면 실제 동작 스크립트가 바뀌지 않는다. `/api/previs/generate` 등의 별칭은 같은 핸들러를 가리킨다. URL 별칭 자체가 중복 실행 원인은 아니다.

### 시나리오

`shortform.js` → `POST /api/shortform/scenario` → `api/scenario/router.py` → 안전성 검사 → `scenario/shortform_scenario.generate_scenario` → `shared/model_client` → `ai_video/model_gateway` → `ScenarioSessions.save`.

서버는 표시용 씬과 의미 중심 `scenarioProduction.plan`을 저장한다. 시나리오 sessionId와 프리비즈 jobId는 역할이 다르다. usage DB의 session_id NULL 정책은 연결용 sessionId 자체를 없애는 정책이 아니다.

### 프리비즈

`previs-console.js` → `POST /api/previs/generate` → `api/previs/router.chat` → 시나리오·수정 기준 불러오기 → 안전성 검사 → `JobStore.create` → `Service.execute` → `JutsuAgent.run` → `previs/planning/scene_pipeline.run` → `build_scene`.

1. 저장된 의미 설계가 유효하면 `plan_scene`이 Python 변환을 사용한다. 최근 작업의 `designSource=scenarioProduction`, `semanticConversion.aiCalls=0`으로 확인했다.
2. 의미 설계가 없거나 의미 판단이 필요한 수정이면 제한된 설계 호출 분기로 들어간다. 항상 AI 무호출인 것은 아니다.
3. `common_scene_adapter.prepare_scene_execution`과 기존 계약·기능을 사용해 실행 데이터를 구성한다.
4. `scene_compiler.compile_native_program` → 원격 실행 체크포인트 → Blender 실행 → 결과 복원 → 실행 검증 및 제한된 부분 복구.
5. `finish_scene_execution` → 기존 최종화/렌더 → `MediaArchive` → complete 이벤트와 `/api/jobs/{id}/media/{index}`.

현재 production 진입점은 구형 캐릭터·카메라 AI 워커를 병렬로 호출하지 않는다. 이전의 “워커 둘” 및 검증 5회 정책이 최신 경로에도 그대로 적용된다고 설명하면 잘못이다.

### 최종 영상

`POST /api/video/jobs` → `VideoManager.ensure/run` → `_prepare_submission`.

- 신규 준비: 원본 파일 확보·검사 → 실행 계약 추출 → 필요 시 2D 분석·배역 매핑 → 시작 이미지 생성·검사 → 캐릭터별 행동/음성 정보 → Python 프롬프트 조립 → 입력 검사 → 최종 공통 출력 어댑터.
- 준비 재개: 같은 작업의 `preparationCheckpoint`를 복원하고 현재 최종 출력 어댑터부터 재조립한다. 정상 준비 결과를 전부 다시 만들지 않는다.
- 제출: 업로드 → `WanClient.submit` → 작업 조회 → 다운로드 → 설정된 표본 검사/보관/usage 기록.

현재 확인한 경로는 Wan이며 텍스트 모델 게이트웨이를 선택했다고 Seedance 영상 어댑터가 생기지는 않는다. 기본 영상 입력은 시작 이미지 `first_frame`과 텍스트다. 이번 통합 시험에서 MP4·중간/끝 이미지가 영상 공급사에 전송되지 않음을 확인했다. 프리비즈 MP4는 로컬 분석 재료로 사용된다. 과거의 “MP4 직접 전달” 지시와 최신 시작 이미지 단일 전달 정책은 구분해야 한다.

## 어댑터의 실제 순서와 중복 판단

`prepare_scene_execution`은 참조 복구 → 관계 의미 정규화·구조 검사 → 동작 근거 복원 → 필수 객체/최초 상태 복원 → 참조 재검사 → 카메라 조건 및 공간 보정 → 표현 단순화 → 접촉·지지·상대 배치·상태·동작/소품 구성 → 최종 관계·중첩 보정 → 의존성 기록 순으로 처리한다. 이후 Blender 실측 검증이 별도로 수행된다.

참조 검사가 두 번 나오는 것은 중간 객체 복원 때문에 필요하다. 관계 사전 검사와 최종 컴파일도 목적이 달라 일괄 제거하지 않았다. `processingOrder`의 completed 표시는 Python 준비 단계를 지났다는 뜻이며, 실제 Blender 통과의 증거로 사용하면 안 된다.

| 데이터 | 소유 주체 | 후속 단계의 권한 |
|---|---|---|
| 사용자 원문·대사·명시 조건 | 저장된 요청/시나리오 원본 | 임의 삭제·변경 금지 |
| 의미 설계 후보 | scenarioProduction/rawSemanticPlan | 보존 후 검증·변환 |
| 실행 설계 | sceneExecutionDesign | Python 보정 결과를 기준으로 재사용 |
| 원본 AI 수치·설계 | sceneDesignCandidate 등 | 진단·비교용 |
| 실제 결과·측정·실패 | runtimeValidation 등 | 실행 설계와 구분해 보관 |
| 영상 전달 데이터 | execution_contract/output_adapter | 중복·진단을 제거하되 의미·타이밍 보존 |

## 재현 및 수정한 결함

### 1. 압축은 실행됐지만 핵심 중복은 제외돼 있었다

최근 작업은 5단계 압축이 실행됐는데 공통 본문 13,370자는 그대로였다. 원문과 원래 장면 설명, 의미 설계 JSON, 실행 계약이 같은 상태를 각각 서술했다. 실행 계약 안에서도 객체별 행동과 continuity 변경, 객체별 반복 필드, 측정 좌표로 유도되는 상대 분류가 중복됐다.

수정: 실측 실행 계약이 있으면 의미 설계의 실행 상태 사본을 전달하지 않고 최종 영상 전용 의미 정보만 유지한다. 중복 원문은 완전 일치하는 긴 문단만 통합한다. 객체 행동과 동일한 continuity 변경은 단일 정보원을 가리키게 한다. 측정 좌표가 없는 관계, 상대 변화가 있는 구간, 명시적으로 필요한 관계는 유지한다. 원본 계약과 아카이브는 수정하지 않는다. 최종 조립 후 한도와 필수 문구를 다시 확인한다.

구형 준비 체크포인트도 자신이 저장한 의미 데이터를 기준으로 압축한다. 현재 화면의 다른 시나리오로 갈아 끼우지 않는다.

| 실제 실패 job | 수정 전 최소 글자 | 수정 후 글자 | 추가 AI |
|---|---:|---:|---:|
| 01d42f0c… | 24,234 | 19,642 | 0 |
| 2639ac3c… | 23,569 | 19,945 | 0 |
| 68fa96ba… | 23,412 | 19,788 | 0 |
| b514444a… | 23,312 | 18,720 | 0 |
| f7910f78… | 25,043 | 19,010 | 0 |

5건 모두 20,000자 한도를 통과했다. 8,000자 목표나 전체 5만 토큰 목표를 달성했다고 판단하지 않는다. 최종 전달 글자와 전체 LLM 입력 토큰은 다른 수치다. 실제 최신 실패 작업은 공급사 제출 전까지 AI 7회, 전체 모달리티 30,936토큰, 텍스트 24,055토큰을 사용했다.

### 2. 저장은 됐지만 재개 조건이 구형 실행 설계만 인식했다

서비스 체크포인트·store 재개 판정이 `sceneDesign/rawSceneDirection`을 우선해 새 `rawSemanticPlan/scenarioProduction.plan`을 놓쳤다. 유효한 의미 후보가 있어도 저장/재개가 안 되거나 불필요한 설계 재시도가 가능했다.

수정: 기존 복구 모듈에 의미 후보 판정을 통합하고 서비스와 store가 함께 사용한다. 객체·구간이 없는 빈 후보는 여전히 거부한다. 동일 작업·버전·원격 작업 중복 방지 조건은 유지한다. 저장 후보 재개 시험은 추가 AI 없이 통과했다.

### 3. 보정 후 결과가 아카이브에서 원본 설계로 돌아갔다

메모리에는 `sceneExecutionDesign`이 있지만 `save_scene_reference`의 `sceneDesign`은 보정 전 후보였다. 재시작·불러오기·후속 영상 준비가 서로 다른 설계를 볼 수 있었다. round-trip 시험에서 실제 실행 위치 `[2,0,0]`이 후보 위치 `[0,0,0]`으로 되돌아가는 것을 재현했다.

수정: 아카이브와 source API의 기준 설계를 실행 설계로 통일하고, 후보는 `sceneDesignCandidate`로 보존한다. 원본 실측 검증은 별도다. 이전 아카이브에 실행 설계가 없으면 이를 상상해 복원하지 않는다.

### 4. 소품마다 양손 기본값을 넣어 충돌했다

의미 변환 두 곳이 소유 관계만 있어도 `heldHand=both`를 설정했다. 기존 손 배정은 Python이 새로 추가한 두 소품에만 적용돼, 처음부터 AI 설계에 있던 종이·펜은 빠졌다.

수정: 의미 변환에서 양손 기본값을 제거하고, 기존 최초 상태 복원 단계에서 모든 미배정 소품에 공통 손 배정을 적용한다. 명시된 손과 유효한 기존 배정은 보존한다. 실제 용량 부족은 해결됐다고 기록하지 않는다.

같은 8개 객체, 10초·16:9·240프레임을 로컬 Blender로 실행했다. 수정 전 `hand_ownership_conflict`와 declarativeValidation 실패를 재현했고, 수정 후 중첩·공간·관계·가시성·카메라 검증이 통과했다. 이것은 최종 실사 영상 품질 검증이 아니다.

### 5. 음악 기본값이 공통 정책을 덮어썼다

API의 `audioMode=generated`는 오디오 첨부가 없을 때 사용되는데, 준비 코드가 이를 무조건 BGM 생성 지시로 바꿨다. “사용자 요청이 있을 때만 음악” 공통 정책과 충돌했다.

수정: generated 모드의 무조건 음악 지시를 제거하고 기존 오디오 정책을 따른다. 첨부 BGM 모드의 음성 전용 지시는 유지한다. 구형 체크포인트의 정확히 일치하는 폐기 서버 문구만 제거한다. 사용자 음악 요청은 지우지 않는다. 실제 생성 음원·립싱크 품질은 이번에 시험하지 않았다.

### 6. 검사할 필수 조건이 없는데 통과로 표시했다

최신 의미 변환의 typed requirement 목록이 비어 있어 `not issues`만으로 passed=True가 됐다. 사용자 의도 전체를 검증한 것이 아니었다.

수정: 검사 가능한 typed 필수 조건이 없으면 `passed=null`, `assessment=no_typed_source_requirements`, `intentCoverage=not_certified`로 기록한다. 실제 필수 위반은 False 및 기존 차단 정책을 유지한다. 파일 생성 성공과 사용자 의도 충족을 분리한다.

## 중복·미사용 경로 정리

| 경로/기능 | 확인 결과 | 조치 |
|---|---|---|
| JutsuAgent의 구형 `_prepare_scene` 및 eager import | 현재 API 진입점은 scene_pipeline이며 이 private 경로를 호출하지 않음 | private 진입점·구형 의존 import 제거 |
| video_generation/camera_reference의 agent 경유 도구 import | 실행 주체를 불필요하게 우회 | shared.model_client/remote_tools에서 직접 import |
| 구형 previs_planning/previs_workers/previs_execution | 과거 구현·테스트용, 현재 API 실행 경로 아님 | 무조건 삭제하지 않음. 현재 엔트리에서 분리 |
| review_previs AI 화면 검사 | 정의·테스트는 있으나 production 호출자 없음 | 미사용으로 보고. 새 AI 호출을 연결하지 않음 |
| optimize_video_prompt | 현재 assemble_only=True, Python 조립 | 구형 AI 재작성 분기는 비활성 경로로 구분 |
| fit_video_prompt AI 압축 | 현재 최종 출력 경로에서 사용하지 않음 | 비활성 경로로 구분 |
| API URL 별칭 | 같은 함수로 연결 | 중복 생성으로 오판하지 않음 |
| Blender resources 문자열 | 동적 삽입/exec 사용 | 참조 0건만으로 삭제하지 않음 |

## AI 호출 지점과 재사용

| 목적 | 실제 호출 조건·주체 | 평가 |
|---|---|---|
| 입력 인젝션·수위·moderation | safety.prompt_filter, combined 또는 병렬 분기 | 목적이 다른 검사. 선택 분기와 재사용 여부 구분 필요 |
| 의미 시나리오 | shortform_scenario | 필수 생성 호출 |
| 프리비즈 설계 | scene_pipeline | 저장 의미 설계가 있으면 Python 재사용. 부족/수정 시 호출 |
| 구형 캐릭터/카메라 워커 | previs_workers | 현재 API에서는 호출 안 됨 |
| 프리비즈 AI 화면 검증 | previs_visual_review | 호출자 없음. 활성화됐다고 표시 불가 |
| 프리비즈 2D/에셋·시트 분석과 매핑 | SpatialGuideBuilder | native 객체 ID 없는 입력에서 분석·캐시 재사용 한계 |
| 통합 기획·부분 보완 | assets의 준비 분기 | 원본·체크포인트 있으면 재사용. 분기별 필요성 다름 |
| 시작 이미지 | 이미지 editor | 현재 단일 시작 이미지 경로. 시트/보정/오류 재시도는 별도여서 전체 이미지 호출 무조건 1회는 아님 |
| 가이드 이미지 검사 | verify_guide_response | 입력 준비 검사, 최종 영상 검증과 다름 |
| 캐릭터별 음성/행동 | character profiles | 준비 결과 재사용 경로 있음. 사용자 대사와 중복 가능 |
| 영상 프롬프트 작성 | optimize_video_prompt | 현재 Python 조립이므로 추가 LLM 0 |
| 최종 입력 검토 | video input review | 생성 전 활성 분기 확인 |
| 공급사 영상 생성 | Wan.submit/poll | LLM 토큰과 구분, 원격 자원 사용 |
| 최종 영상 표본 검사 | output review 설정 분기 | 생략/미판정과 실제 검사를 구분해야 함 |

완료된 준비 체크포인트를 통한 회귀에서는 분석·이미지·검사를 재호출하지 않고 최종 조립과 공급사 요청만 실행했다. 새 작업 전체가 항상 이 수의 호출로 끝난다는 의미는 아니다.

## 기존 요청의 실제 적용 여부

이력에서 서로 되돌린 정책은 최신 명시 요구 기준으로 분류했다. 아래의 “코드 확인”은 실제 유료 공급사 결과까지 검증했다는 뜻이 아니다.

| 이전 요구/정책 | 현재 판정 | 근거·한계 |
|---|---|---|
| 시나리오·프리비즈·영상 3단계 | 적용 | 실제 라우터와 저장 주체 분리 |
| 기존 의미 시나리오 재사용 | 적용/이번 재개 보완 | 실제 최신 designSource, 통합 시험 |
| AI는 의미, Python은 실행 수치 | 부분 적용 | 의미 경로는 변환, 구형/수정 실행 JSON도 수용 |
| 구형·신형 반환 모두 수용 | 부분 적용 | 회귀 확인. 모든 미지 schema 수용 보장은 없음 |
| 원본 후보와 실행 데이터 분리 | 이번 저장 경로 수정 | 아카이브 round-trip 통과 |
| 관계 의미/참조 선행 검사 | 적용 | 공통 어댑터 선행 단계 |
| 참조 누락 복원/대체 | 부분 적용 | 기존 매핑·보류 정책, 의미가 부족하면 차단 가능 |
| 소유·착석·탑승과 단순 배치 구분 | 부분 적용 | 의미 정규화 및 proxy. 전 유형 자동 완성 아님 |
| 객체 중첩·최소 이동 보정 | 적용/범위 제한 | 계획·Blender 재검증, 원래 정상 위치 보존 시험 |
| 종속 소품/카메라 재계산 | 부분 적용 | 실행 의존성·재구성 경로 존재, 모든 관계 실패 복구는 아님 |
| 복잡 관계 단순화·숨김 | 부분 적용 | proxy/deferred 기록 및 전달, 모든 오류가 여기에 연결되진 않음 |
| 배경→사물→사람 구성 | 부분 적용 | 공통 컴파일/상태 의존성 사용. 구형 워커 순서를 현 경로로 설명하면 부정확 |
| 최초 상태·이후 상태 상속 | 적용/범위 제한 | semanticConversion/continuity, 최종 영상 순응 미검증 |
| 시작 1초 내 행동 | 부분 적용 | 계획 및 동작 보정 존재, 모든 반환에 대한 실제 무idle 보장은 없음 |
| 사물 형상 강화 | 코드 확인 | scene_props/컴파일러 사용. 전체 카탈로그 시각 검수 미실시 |
| 카메라 유형별 보정·실측 | 적용/범위 제한 | 동적 구간·경계·Blender 검사. 모든 복구 가능 아님 |
| 벽 가림·화면 잘림 검사 | 적용 | visibility/카메라 측정. 실제 영화 영상 미검증 |
| 비율 자동 계산 | 코드 확인 | aspect·카메라·렌더 설정. 이번 16:9 실행만 검증 |
| 프리비즈 AI 화면 검증 | 미사용/미적용 | review_previs production caller 없음 |
| 검증 5회 | 현 정책과 불일치 | 구형 SCENE_REVIEW_LIMIT=5. 현 설계 1+부분 보완·별도 실행 복구 |
| 추가 AI 최소화 | 부분 적용 | 저장 의미 변환 0회. 2D 매핑 등 추가 분석 남음 |
| 실패 단계만 재개 | 이번 보완/부분 적용 | semantic resume·video preparation 경로 시험 |
| 모든 오류의 부분 복구 | 미완 | 중첩·카메라 외 상호작용 충돌 dispatch 공백 존재 |
| direct-video 대체 생성 | 미구현 | directVideoHandoff는 not_ready 메타데이터이며 실제 제출 경로 없음 |
| 동일 오류 반복 호출 제한 | 부분 적용 | 작업 내부 budget/fingerprint. 새 POST 전체 중복은 별도 |
| 캐릭터/카메라 AI 워커 2개 | 현재 미사용 | Python scene_pipeline이 실제 진입점 |
| 손을 자연스럽게 둠 | 코드 확인 | 프롬프트 정책. 소품 배정 충돌은 이번 공통 수정 |
| 대사 원문·화자·순서 보존 | 부분 적용/오류 발견 | 원문 보관되나 순차 발언의 simultaneous 오분류 남음 |
| 한국어/영어·개별 목소리 | 프롬프트·profile 구현 | 공급사 실제 음성 매칭은 보장/이번 검증 불가 |
| 요청 시에만 음악 | 이번 충돌 제거 | generated 모드의 무조건 BGM 문구 제거 |
| 오디오 true / 첨부 BGM+음성 | 코드 확인 | 공급사 audio true, bgm mode와 후처리 분리. 실음원 미검증 |
| 프리비즈 MP4 직접 전달 | 최신 정책에서 사용 안 함 | 분석 재료이며 이번 공급사 body에는 없음 |
| 시작 이미지 고정, 중간·끝 비전달 | 적용 | 통합 body first_frame 1개, 다른 scene image 없음 |
| 시작/끝 이미지 각 1회 강제 | 최신 정책과 다름 | 끝 고정 해제 정책 유지. 전체 image API 총 1회 보장은 아님 |
| 에셋 ID·배역 고정·재사용 | 부분 적용 | native/sourceID 캐시는 있으나 현재 2D fallback 식별 문제 |
| 5인 통합 이미지 분리 | 코드 확인 | character_sheet_adapter 경로. 이번 새 시트 생성 미실시 |
| 공간 가이드 폐기 | 완전 폐기 아님 | 시작 이미지 준비에 SpatialGuideBuilder 여전히 사용 |
| 영상 전달 데이터/원본 분리 | 이번 중복 보완 | 원본 유지, compact payload 생성 |
| 최종 프롬프트 약 8,000자 | 미달 | 실제 실패 재현은 18,720~19,945자 |
| 전체 약 5만 토큰 목표 | 비교 검증 필요 | 최신 단일 video 단계 30,936. 3단계 새 유료 시험 없음 |
| 텍스트 모델 선택·fallback | 코드 확인 | model_gateway 분리, 실공급사 장애/할당량은 이번 미호출 |
| 복수 영상 모델 공용화 | 부분 적용 | 공용 준비와 Wan 어댑터, Seedance 구현은 별도 |
| duration 30/60 선택 | 프론트 코드 확인 | 공급사별 지원 길이와 구분. 긴 영상 생성 미검증 |
| 시나리오에서 빈 추가 요청으로 생성 | 적용 | sessionId 저장 설계, 통합 API 시험 |
| 새 시나리오 시 화면 초기화·대기 | 프론트 코드 확인 | 실행 중 전환 제어. 이번 브라우저 조작 미실시 |
| 이전 프리비즈 불러오기·수정 | 부분 적용 | archive 기준 설계 이번 보완, 구형 데이터 한계 |
| History 메모·숨김·삭제·성공 영상 | 프론트/라우터 코드 확인 | 별도 기능. 이번 실제 사용자 기록 삭제 안 함 |
| runtime 영속성 | 코드 확인 | ai_video/runtime + 저장 repository. 운영 mount 미검증 |
| 로컬·운영 인증/헬스체크 | 코드·로컬 상태 확인 | 운영 OAuth/동시 로그인 실험 안 함 |
| 안전성·인젝션·수위 검사 | 실제 활성/시험 포함 | combined/병렬 분기, 실패 시 생성 차단 |
| 비속어 문맥 처리 | 코드/회귀 확인 | 광범위 실제 언어 품질 보장은 아님 |
| 사용량 모듈화·모델별 집계 | 코드/회귀 확인 | 실제 MariaDB 행은 이번 미조회 |
| DB 체크박스 우선·제외 DB·session NULL | 코드 확인 | usage_database 정책, DB 외부 전송 없음 |
| mb_id 조회·3단계 context | 코드 확인 | linked_id 경로, 운영 값 검증은 안 함 |
| Wan 해상도×초 비용 | 코드/회귀 확인 | 실제 청구/환율/요금 변경 검증 아님 |
| complete 중심 API 응답 | 적용 | completeOnly 기본, 장기 대기·클라이언트 timeout 별도 |
| 조용한 로그·도구 목록 로그만 | 코드 확인 | production 로그 전체 억제는 아님 |

## 실제 검증 결과

- 수정 전 전체 시험: 1,082 통과, 기존 실패 2개.
- 신규 회귀 15개 추가 후 전체 시험: **1,097 통과, 동일한 기존 실패 2개**. 신규 실패 없음.
- 핵심 조합 시험: 24개 통과. 아카이브·손 배정·재개·5개 한도 초과 및 API 통합 포함.
- 실제 로컬 Blender: 같은 저장 의미 설계에서 손 소유 충돌 실패 → 수정 후 240프레임의 공간·관계·가시성·카메라 검증 통과. AI 호출 0회.
- 실제 FastAPI 진입점 통합: 시나리오 POST → 프리비즈 POST/완료/source → 에셋 업로드 → 영상 작업 및 준비 재개 → Wan 요청 body 검증 → 완료 미디어. 외부 I/O만 고정 응답. Wan 제출 1회, 10초/480P/첫 이미지 1개. 테스트용 단색 MP4는 품질 평가 대상이 아니다.
- 로컬 반영 확인: 127.0.0.1:9000 서버 PID 22332로 재시작. `/health` 정상, 콘솔 HTTP 200, Higgsfield 상태 connected. 실제 반영 프로젝트에서 전체 시험도 동일하게 1,097 통과·2 실패(54.51초). 운영 서버 재시작은 하지 않았다.
- 기존 실패: `test_missing_background_is_identified_for_repair`는 추가 진단 필드가 예상 dict와 다른 문제, `test_shared_rules_are_compact_and_user_words_remain`는 4,192자 공통 프롬프트가 기대 3,000자 미만을 넘는 문제다. 실패를 감추거나 테스트 기준을 완화하지 않았다.

## 미해결 사항과 다음 정리 순서

1. **발언 순서 의미 오류:** 원문에 순서대로 발언이 있어도 “함께 자료 검토”라는 다른 문맥 때문에 7개 대사를 simultaneous로 분류한 실제 데이터를 확인했다. 대사 원문 보관만으로 해결되지 않는다. 이번 실행 경로 감사에서 발견했으며 수정 완료로 표시하지 않는다.
2. **전체 상호작용 복구 공백:** `relationship_pose_mismatch` 등은 기존 정상 장면 재사용 후 부분 복구가 전부 연결된 상태가 아니다. 중첩·카메라 자동 복구를 모든 관계 오류의 복구로 확대 설명하면 안 된다.
3. **AI 화면 검증 비연결:** 함수와 동의 이력만 있고 실제 caller가 없다. 신규 호출을 추가하기 전 호출 목적·토큰 예산을 먼저 확정해야 한다.
4. **실측 geometry→에셋 ID 연결 공백:** 최신 작업에 투영 실측은 있으나 `native_scene_manifest`는 spatialManifestRef에 의존한다. 그 값이 없어 2D 분석으로 돌아가며 native ID 기반 캐시가 충분히 재사용되지 않는다. visibility를 임의 True로 채워 분석을 생략하는 방식은 적용하지 않았다.
5. **중복 요청 범위:** 영상 제출은 requestId/제출 상태 보호가 있으나 신규 프리비즈 POST 전체의 멱등성이 없다. 브라우저가 별도 POST를 보내면 별도 job이 생길 수 있다.
6. **검증 budget 정책:** 구형 5회·현재 설계/보완/실행 복구 budget이 다르다. 이번에는 무조건 5회 재호출로 바꾸지 않았다.
7. **내부 성공/의도 성공:** typed 조건이 없는 경우 미판정으로 바꿨지만 사용자 원문 전체를 완전하게 검증하는 일반 판정기는 없다. 일부 품질 경고가 남아 completed가 될 수 있다.
8. **이전 아카이브:** 보정된 실행 설계가 저장되지 않은 기존 파일은 이번 저장 정책만으로 실측 설계를 되찾을 수 없다. 원본 후보와 실제 결과를 함께 보고 재컴파일 여부를 판단해야 한다.
9. **최종 모델 출력 품질:** 새 유료 영상 생성·얼굴 유지·립싱크·장면 연속성·운영 usage 행·운영 배포를 검증하지 않았다. 입력 경로 시험과 구분한다.
10. 기존 공통 프롬프트 4,192자와 2D 매핑/profile/검토 간 정보 중복은 추가 최적화 대상이다. 이번 입력 조립 성공을 토큰 1/3 달성으로 보고하지 않는다.

## 수정 파일

실제 경로의 루트는 `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs`다. 아래 목록은 이번 변경 파일이며 기존 runtime 작업은 수정하거나 삭제하지 않았다.

- [ai_video/video_higgsfield_jutsu/python_backend/video/prompts/output_adapter.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/video/prompts/output_adapter.py)
- [ai_video/video_higgsfield_jutsu/python_backend/video/preparation/video_preparation.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/video/preparation/video_preparation.py)
- [ai_video/video_higgsfield_jutsu/python_backend/scenario/scenario_session.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scenario/scenario_session.py)
- [ai_video/video_higgsfield_jutsu/python_backend/api/service.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/api/service.py)
- [ai_video/video_higgsfield_jutsu/python_backend/storage/store.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/storage/store.py)
- [ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_adapter_recovery.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_adapter_recovery.py)
- [ai_video/video_higgsfield_jutsu/python_backend/api/previs/router.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/api/previs/router.py)
- [ai_video/video_higgsfield_jutsu/python_backend/previs/agent.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/agent.py)
- [ai_video/video_higgsfield_jutsu/python_backend/video/video_generation.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/video/video_generation.py)
- [ai_video/video_higgsfield_jutsu/python_backend/previs/camera/camera_reference.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/camera/camera_reference.py)
- [tests/video/test_execution_audit.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/video/test_execution_audit.py)
- [tests/previs/test_semantic_resume_audit.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/previs/test_semantic_resume_audit.py)
- [tests/integration/test_pipeline_entry_to_submit.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/integration/test_pipeline_entry_to_submit.py)
- [docs/audits/execution_audit_20261201.md](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/docs/audits/execution_audit_20261201.md)
- [docs/audits/execution_audit_inventory_20261201.json](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/docs/audits/execution_audit_inventory_20261201.json)
- [tests/video/fixtures/overflow-01d42f0c-29e4-4f9b-9d86-612c214fe8ce.json](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/video/fixtures/overflow-01d42f0c-29e4-4f9b-9d86-612c214fe8ce.json)
- [tests/video/fixtures/overflow-2639ac3c-138d-4520-929c-bbf5f6fc61d7.json](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/video/fixtures/overflow-2639ac3c-138d-4520-929c-bbf5f6fc61d7.json)
- [tests/video/fixtures/overflow-68fa96ba-f104-4a43-b745-bd32fc864dea.json](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/video/fixtures/overflow-68fa96ba-f104-4a43-b745-bd32fc864dea.json)
- [tests/video/fixtures/overflow-b514444a-a14d-4dc7-8732-89c248a08d0a.json](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/video/fixtures/overflow-b514444a-a14d-4dc7-8732-89c248a08d0a.json)
- [tests/video/fixtures/overflow-f7910f78-d079-4f52-afd6-51cc2a0801ba.json](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/video/fixtures/overflow-f7910f78-d079-4f52-afd6-51cc2a0801ba.json)
- [tests/integration/fixtures/recorded_previs_result.json](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/integration/fixtures/recorded_previs_result.json)
- [ai_video/video_higgsfield_jutsu/python_backend/scenario/production_plan.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scenario/production_plan.py)
- [ai_video/video_higgsfield_jutsu/python_backend/previs/planning/object_union.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/object_union.py)
- [ai_video/video_higgsfield_jutsu/python_backend/storage/media_archive.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/storage/media_archive.py)
- [ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_pipeline.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_pipeline.py)
