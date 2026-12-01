# 시나리오 생성 모듈 구성

2026-12-01 기준. 경로는 `ai_video/video_higgsfield_jutsu/python_backend/` 기준입니다.

## 호출 흐름

`api/scenario/router.py` → `scenario/service.py` → `scenario/shortform_scenario.py`
→ `scenario/response_adapter.py` → `scenario/scenario_document.py`
→ `scenario/session_workflow.py` → `scenario/repository.py`

HTTP 라우터는 요청 크기·JSON·모델·메타데이터를 확인하고 오류를 HTTP 상태로 변환합니다.
서비스는 실행 슬롯, 사용량 수집 시작·종료, 세션 ID와 작업 ID 발급, 저장을 담당합니다.
생성 함수는 admission과 시나리오 구체화를 한 번의 공급사 요청으로 처리하고 실제 호출 추적을 보존합니다.
응답 어댑터는 기존 admission 계약 확인 후 모델 독립적인 시나리오 정규화·씬 표시 변환을 연결합니다.

## 편집·전달

- `session_workflow.py`: 최종 사용자 문장 검증, 세션 레코드 구성, 공개 응답 구성. 잘못된 편집은 원본 레코드를 부분 변경하지 않습니다.
- `repository.py`: 기존 JSON 저장 디렉터리와 원자적 파일 교체 방식 유지. 별도 저장소를 만들지 않습니다.
- `scenario_session.py`: 프리비즈 본문 구성, 원본 해시, 과거 유효 설계 재사용 판정. 저장·영상 전달 함수는 기존 import 호환을 위해 재노출합니다.
- `delivery.py`: 후속 최종 영상 연출 전달과 과거 직렬화 자료의 전달문 축약. 구현을 중복하지 않습니다.
- `prompt_builder.py`, `scenario_system.txt`: 기존 간결한 시나리오 지침과 요청 구성 유지.

사용자 편집은 AI를 호출하지 않습니다. 수정된 문장과 충돌하는 기존 실행 설계는 폐기합니다.
신규 시나리오는 최종 화면 문장을 원본으로 기존 프리비즈 설계 단계에 전달합니다.

## 검증 결과

- 시나리오·콘솔·구조·사용량 관련 테스트: **92 passed**.
- 전체 `python -B -m pytest tests -q -p no:cacheprovider --tb=short`: **1116 passed, 8 failed**.
- Python 구문 검사 12개 파일 및 `git diff --check` 통과.
- 편집 경계값, 잘못된 편집의 원본 불변성, 자유 문장 보존, 과거 import 호환, 생성/저장 실패 시 사용량 종료를 직접 검증했습니다.
- 실제 Blender 실행·프리비즈 렌더링·Wan 영상 생성, 배포 및 서버 재시작은 수행하지 않았습니다.

전체 테스트의 남은 실패:

1. `tests/assets/test_workflow_mapping_improvements.py::test_missing_background_is_identified_for_repair`: 진단에 추가된 `name/sourceIndex`와 기대값 불일치.
2. `tests/integration/test_pipeline_entry_to_submit.py::test_api_scenario_previs_saved_preparation_to_real_wan_payload`: 제거된 개별 `filter_user_prompts` 경로와 과거 `productionPlan` 반환을 전제한 fixture.
3. `tests/previs/test_semantic_compilation.py::test_direct_card_edit_preserves_original_plan_and_uses_effective_action`: 사용자 편집 후 과거 설계 재사용을 기대하며 현재 폐기 정책과 충돌.
4. `tests/previs/test_structured_meaning.py::test_typed_compound_preserves_parallel_channels_and_sequence`: typed 복합 행동의 beat 분리 기대값.
5. `tests/previs/test_structured_meaning.py::test_typed_camera_keeps_shot_targets_and_motion`: typed 카메라 shots 보존 기대값.
6. `tests/previs/test_structured_meaning.py::test_legacy_unknown_is_not_presented_as_an_implemented_idle`: 미지원 동작 capability 기록 기대값.
7. `tests/previs/test_structured_meaning.py::test_structured_fields_survive_common_normalization`: 기존 production plan 정규화의 구조화 필드 보존 기대값.
8. `tests/video/test_token_optimization.py::TokenOptimizationTests::test_shared_rules_are_compact_and_user_words_remain`: 영상 공통 지시문 4192자와 3000자 미만 기대값 불일치.

위 실패들을 통과시키기 위해 검증을 해제하거나 현재 시나리오 정책을 되돌리지 않았습니다. 전체 테스트 성공으로 보고하지 않습니다.

## 테스트 중 실제 호출 발생

첫 전체 회귀 테스트에서 라우터 생성 시 생성 함수를 고정한 탓에, 이후 설치한 일부 모의 함수가 반영되지 않아 실제 모델 요청이 발생했습니다.
호출 시점에 의존성을 확인하도록 수정했고, 이후 사용량 테스트의 모의 토큰·단일 등록·세션 연결 검증이 모두 통과했습니다.
이 첫 실행은 외부 호출 없는 검증으로 간주하지 않으며 실제 토큰 비용은 집계하지 않았습니다.
이후 전체 재검증에서 해당 사용량 테스트 실패는 해소되었습니다.
