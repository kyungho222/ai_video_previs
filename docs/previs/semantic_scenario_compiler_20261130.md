# 의미 중심 시나리오의 Python 직접 실행 변환 (2026-11-30)

## 적용 경로
- scenarioProduction.plan이 있으면 기존 의미 설계를 복사하여 사용하며 전체 실행 JSON 설계를 AI에 다시 요청하지 않는다.
- 원본 plan은 보존하고, displayOverrides → 최신 사용자 요청 순으로 적용한 결과를 semanticConversion.effectivePlan에 별도 저장한다.
- 객체 ID, 최초 자세·소지 상태, 순서, 대사 및 최종 전용 연출은 유지한다. 실행 ID 제약이 있는 경우 원본 ID→실행 ID 매핑을 별도 보관한다.
- Python에서 기본 크기·간격·좌표·시간 배분·카메라 수치를 작성하고 기존 공통 어댑터/실행 계약/공간 복구를 재사용한다.
- 발언·노래·시선·카메라 변경에는 기존 루트 위치를 상속한다. 단순 카메라 구간 변경은 같은 물리 sceneId를 유지한다. 근거가 있는 장소·시간 전환은 허용한다.
- 사회적 관계는 물리 제약으로 만들지 않는다. 명확한 소유는 heldBy, 상대 배치는 초기 공간 관계로 처리한다. 정밀 구현이 어려운 관계·세부 행동은 원문을 남기고 최종 영상 모델로 위임한다.
- 수정 시 이전 effectivePlan과 실제 실행 객체의 위치·크기·방향을 재사용한다. 보관·수정 기준·source API·진단 정보까지 의미 설계와 변환 이력을 연결한다.

## 추가 AI 호출 및 실패 정책
- 유효하고 추가 수정이 없는 의미 설계: 추가 장면 설계 호출 0회. 입장 안전 검사/설정된 결과 AI 검사는 별도 정책을 유지한다.
- Python에서 의미를 확정할 수 없는 수정/참조: 기존 보완 모듈의 작업 공용 한도로 부분 보완 최대 1회, 최대 6필드/입력 6000자/출력 1200토큰. 전체 시나리오나 실행 JSON 재설계 금지.
- 부분 보완은 원문 증거와 기존 객체 ID를 검증한다. 근거 없는 핵심 객체 매핑이나 최신 요청 누락을 성공으로 숨기지 않는다.
- 수치·규격 문제는 기존 Python 복구를 먼저 사용한다. 실행 오류 시 기존 공간/카메라 부분 복구 경로를 사용하며 의미 설계를 다시 AI에 전체 재설계시키지 않는다.
- 미구현 세부 표현은 deferredExpressions에 기록하고 executionConfirmed=false로 유지한다.

## 최종 영상
원본 plan을 덮어쓰지 않고 effectivePlan의 초기 상태·관계·연속성·상태 변경·발언·최종 연출을 영상 준비 단계에 전달한다. 시작 이미지 1장 전달 정책은 유지한다. 영상 생성/공급사 호출 자체는 변경하지 않았다.

## 검증
- 최초 회귀 테스트 6개는 기존 전체 AI 재요청으로 실패함을 확인한 뒤 구현.
- 저장된 남녀 아이돌 시나리오를 10초 16:9로 직접 변환하고 로컬 Blender에서 실행: 추가 AI 설계 호출 0회, 240프레임의 공간·중첩·가시성·카메라 검사 통과.
- 전체 declarativeValidation은 통과로 표시하지 않았다. 기존 검사기의 카메라 접근 문장→인물 접근 행동 오인 경고가 남아 있다. 이번 작업에서 해당 검사기를 완화하지 않았다.
- 새 유료 생성, 원격 프로젝트 변경 또는 최종 영상 품질 테스트는 수행하지 않았다.

- 전체 회귀 테스트: 1001개 통과, 기존 실패 2개(공통 프롬프트 길이 기대값, 에셋 오류 정보 기대값) 유지. 최종 변경 후 관련 테스트 31개 통과.

- 실제 프로젝트 최종 전체 회귀 테스트: **1003개 통과**, 위 기존 실패 2개 유지. 로컬 서버 재시작 및 health/console 응답 확인.

## 수정 파일 (절대 경로)
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scenario/production_plan.py
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scenario/scenario_session.py
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/common_scene_adapter.py
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_pipeline.py
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_revision.py
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/storage/store.py
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/storage/media_archive.py
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/api/previs/router.py
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/validation/previs_diagnostics.py
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/video/preparation/video_preparation.py
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/previs/test_semantic_compilation.py
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/scenario/test_scenario_presentation.py
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/docs/previs/semantic_scenario_compiler_20261130.md
