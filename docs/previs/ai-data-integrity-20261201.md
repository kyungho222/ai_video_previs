# AI 반환 데이터 무결성 및 복구 검증

대상 원본 작업: `22d0fb11-4b23-43cd-aace-7d43a4d45796`.
원본 체크포인트는 변경하지 않았습니다.

## 확인한 원인

저장된 `rawSceneModelResponse`의 텍스트는 9694자입니다. `objects[0]`에 `id/label/kind/role/source/assetRefs/initialState`
7개 필드 묶음이 6번 반복되어 있었습니다. 일반 JSON 사전 파서는 마지막 객체만 남겼습니다.
배열 요소가 아니라 객체 내부에서 레코드가 연달아 출력된 것입니다. 중복 키 파싱 후에는 단순 정규화로 앞의 객체를 되찾을 수 없습니다.

추가로 세 구간의 `requirements`와 동작 내부 `stateChanges`가 공통 규격의 위치와 달랐습니다.
기존 규격 투영은 이 필드들을 제외할 수 있었습니다. 원본에는 등록된 에셋이 없는데도 가상의 에셋 ID 다섯 개가 들어 있었습니다.

## 코드 변경

- `ai_video/json_integrity.py`: 사전 생성 전 키 순서와 중복을 보존해 검사합니다. 배열 항목에서 완전하고 동일한 필드 묶음이
  서로 다른 ID로 반복될 때만 레코드를 분리합니다. 불완전한 묶음, 같은 ID의 충돌, 일반 객체의 충돌은 실패로 남깁니다.
  동일한 중복 값도 기록하며 `true`와 `1` 등을 같은 값으로 처리하지 않습니다.
- 모델 게이트웨이, 공통 모델 응답 파서, 시나리오 응답, 장면 응답이 공통 파서를 사용합니다.
  애매한 HTTP 응답 중복을 전송 장애로 간주해 재시도하거나 다른 모델로 넘기지 않습니다.
- HTTP 추적에서 파싱 전 `rawResponseText`와 `responseIntegrity`를 보존합니다. 원문 뷰에도 인증정보·바이너리·서명 URL
  마스킹을 적용하면서 중복 키 표현은 유지합니다.
- 기존 `normalize_semantic_candidate`에서 중첩 요구사항과 상태 변경을 범위에 맞게 이동하고, 변경 전후 값과 출처 경로를 기록합니다.
  구간 범위가 불명확한 최상위 상태 변경은 임의로 배정하지 않습니다.
- 미등록 에셋 참조만 제거하고 객체를 유지합니다. 유일하게 일치하는 기존 label 참조는 ID로 연결하며 모호한 이름은 추정하지 않습니다.
  객체·요구사항 ID와 참조 무결성을 검사하고 기존 한도 1회 부분 보완 경로를 유지합니다.
- 같은 공간의 단순 구간 번호 변경을 정규화합니다. 명시된 장소·시간 경계는 보존하며 사용자 원문 근거가 없는 AI의 선언은
  `sourceConfirmed=false`로 구분합니다.
- typed/자연어는 동일한 구조 보완·참조 검사 이후 기존 컴파일러로 전달됩니다. typed 필드를 임시 legacy 형태로 투영할 때
  원본 동작·카메라·상태 변경을 복원하는 기존 경로를 유지합니다. 제외 필드의 값, 보존 위치 및 개수도 추적합니다.
- `modelDataIntegrity`, `semanticIntegrityRecovery`, `semanticConversion.sourceNormalization`을 진단 응답에서 확인할 수 있습니다.
- 실패 체크포인트가 실행 설계를 아직 만들지 못했다면, 저장된 원본 텍스트를 다시 파싱해 복원합니다.
  이미 실행된 정상 설계를 초기화하거나 전체 AI 설계를 다시 요청하지 않습니다.

## 실제 스키마 지원 확인

Gemma 서버에 `response_format.type=json_schema`를 실제 전송한 작은 호환성 검사 1회가 HTTP 200으로 성공했습니다.
요청한 두 항목의 JSON 값이 반환됐습니다. 기존 매핑의 `schema_mode=json_object`를 `json_schema`로 변경했습니다.
자연어 규격 나열만 사용하는 경로에서 실제 스키마 전송으로 바꾼 것입니다.
엄격한 의미 설계 wire schema의 선언된 속성도 required 목록에 포함시켰습니다. 과거 입력은 별도 생성 스키마가 아니라 공통 정규화로 수용합니다.
단, 작은 규격의 성공을 모든 복잡한 생성의 성공 보장으로 해석하지 않습니다.

## 저장 응답 재생과 실제 실행

1. 원본 응답 재사용: 객체 **1 → 6개**, 요구사항 **3개**, 상태 변경 **4개**를 복원했습니다.
   사용자 원문과 원본 응답은 변경하지 않았으며 가상 에셋 참조 5개만 제거했습니다.
2. 정규화·실행 분리 검증에서는 추가 AI 없이 기존 Python 컴파일로 **6객체·8샷** 설계를 만들었습니다.
   실제 Higgsfield Blender 프로젝트 `2c73a25a-a959-41ab-86ab-2d6353cd2b43`에 실행됐습니다.
3. 실제 실행 후 필수 카메라 요구사항 3개의 `value`가 없어 검증 근거를 확정하지 못했습니다.
   작업 `03eace1c-4f39-492a-87f7-c5a42277c8a1`은 실패로 유지했습니다.
4. 최종 자동 복구 경로의 별도 재생 `ae35b1ef-b5e0-44da-8a9e-dccb0071f298`에서는 기존 부분 보완 예산 1회를 사용해
   누락된 요구사항만 요청했습니다. 서버가 출력 한도에 도달하며 JSON을 닫지 못해 적용하지 않았습니다.
   재시도나 전체 설계 재요청은 하지 않았습니다. 따라서 최종 자동 경로의 정상 완료는 검증되지 않았습니다.
5. 이미 실제 실행된 장면은 별도 검토용으로만 렌더링했습니다. **10초, 640×360, H.264, 164396바이트** MP4가 생성됐습니다.
   `ai_video/runtime/archive/03eace1c-4f39-492a-87f7-c5a42277c8a1-0.mp4`.
   `approved=false`, `status=diagnostic_render_only`이며 필수 요구사항 검증을 해제하거나 성공으로 바꾸지 않았습니다.
   창문 중심의 시작 구도 등 연출 미확정 문제가 있으므로 의도 충족 영상으로 보고하지 않습니다.

새 실제 AI HTTP 호출: **2회** — 스키마 검사 1회(113토큰), 부분 보완 1회(2350토큰), 합계 **2463토큰**.
전체 장면 설계 재호출은 **0회**입니다. MCP 도구·Blender 렌더링 호출은 AI 토큰 호출과 구분합니다.
사용량 DB 등록은 꺼 두었고, 로컬 진단·미디어 파일만 저장했습니다. 기존 실행 중인 로컬 웹 서버는 재시작하지 않았습니다.

## 재현 자료

- `tests/previs/fixtures/duplicate-record-response.json`: 실제 원본 응답과 사용자 원문을 복제한 회귀 fixture.
- `tests/previs/test_ai_data_integrity.py`: 실제 실패 응답, 정상 JSON, 중복 변형·경계값, label 참조 호환,
  raw 로그 마스킹, 실제 wire 스키마, 한도 공유 부분 보완 검증.
- `ai_video/runtime/diagnostics/json-schema-probe-20261201.json`: 실제 스키마 검사 응답·사용량.
- `ai_video/runtime/diagnostics/integrity-replay-plan-20261201.json`: 분리 검증에서 만든 실행 설계와 무결성 기록.
- `ai_video/runtime/diagnostics/integrity-replay-result-20261201.json`: 최종 자동 경로의 부분 보완 실패 기록.
- `ai_video/runtime/diagnostics/integrity-diagnostic-render-20261201.json`: 검토용 렌더링 정보와 미확정 요구사항.
- `ai_video/runtime/diagnostics/integrity-final-normalization-20261201.json`: 최종 코드의 정규화와 실제 Blender 좌표 확인 기록.

## 자동 회귀 검증

- 최종 관련 회귀: **142 passed, 1 deselected**. 제외한 항목은 아래에 공개한 수정 전 설계 재사용 기대 테스트입니다.
- 전체 회귀: **1157 passed, 4 failed, 1 skipped**. 이후 진단·호출 집계 보강은 관련 회귀로 다시 확인했습니다.
- `git diff --check`, 변경 Python 모듈 구문 및 strict schema required 목록 검사 통과.

전체 테스트의 남은 실패는 다음과 같습니다. 정책을 되돌리거나 검증을 해제하지 않았습니다.

1. `tests/assets/test_workflow_mapping_improvements.py::test_missing_background_is_identified_for_repair`: 추가된 name/sourceIndex 진단과 기대값 차이.
2. `tests/integration/test_pipeline_entry_to_submit.py::test_api_scenario_previs_saved_preparation_to_real_wan_payload`: 제거된 시나리오 개별 filter_user_prompts 경로와 과거 응답 fixture.
3. `tests/previs/test_semantic_compilation.py::test_direct_card_edit_preserves_original_plan_and_uses_effective_action`: 사용자 편집 후 과거 설계 재사용 기대와 현재 폐기 정책 차이.
4. `tests/video/test_token_optimization.py::TokenOptimizationTests::test_shared_rules_are_compact_and_user_words_remain`: 영상 공통 지시 4192자와 3000자 미만 기대값 차이.

## 남은 사항

객체 정보 소실은 복원했지만 카메라 요구사항의 실행 의미는 아직 확정되지 않았습니다.
공간·구도 검증을 끄거나 원본에 없는 값을 넣어 정상 완료시키지 않았습니다. 부분 응답의 근거가 불완전한 경우도 성공으로 처리하지 않습니다.
실제 자동 경로 성공 및 사용자 연출 의도 충족까지 완료됐다고 볼 수 없습니다.
