# AI 설계 오류 공통 안정화 · 2026-12-01

기존 변환·실행·저장 모듈을 확장했다. 신규 서비스와 추가 생성 모델 호출은 도입하지 않았다.

## 적용 범위

- 새로운 AI 실행 후보 스키마에서 객체 크기/색상과 카메라 각도·렌즈·점유율 수치 반환을 제거했다. 기존 저장 규격은 유지하며 유효한 기존 수치는 검증 대상 힌트로 받는다. 의미 중심 시나리오가 있으면 기존 Python 변환 경로를 재사용한다.
- 사용자 명시 높이·렌즈, 원문에서 유도한 카메라 방향, Python 기본값, AI 수치 힌트를 출처별로 기록한다. 수치 출처 기록은 실제 실행 성공의 증명이 아니다. 원본 후보와 사용자 원문은 변경하지 않는다.
- 저장된 부분 수정 응답 대신 병합된 설계를 우선 재개한다. 객체 ID·배역·에셋·지속 상태 보존은 기존 어댑터를 활용한다.
- 중첩과 카메라 오류가 섞여 있어도 기존 부분 복구기를 중첩→카메라 순으로 연결한다. 결과 불명확한 원격 변경은 먼저 확인한다. 매 복구 뒤 실제 검증을 다시 거치며 잔여 핵심 위반을 통과시키지 않는다.
- 카메라 접근을 인물의 접근 행동으로 잘못 추출하는 공통 주체 판정을 보정했다. 명시적인 인물 이동 트랙은 유지한다.
- 작업별 실제 AI 요청 fingerprint를 기록하여 단계 카운터 초기화와 무관하게 동일 입력 재전송을 막는다. 서로 다른 의미 오류가 반복될 때만 기존 공통 fallback 설정을 사용한다. 동일 오류를 여러 곳에서 관측한 것은 독립 모델 실패로 중복 집계하지 않는다. 기존 공통 부분 보완 1회 한도는 유지한다.
- 내부 공급사 통신 재시도와 논리적 AI 요청은 구분한다. 공급사 사용량 행·실제 모델·입출력 토큰을 함께 기록한다. 사용량 미보고 요청은 0토큰 성공으로 해석하지 않는다.
- 진단 API와 보관 데이터에 stabilizationMetrics 및 executionFieldCompletion을 보존한다. 후보 보존율, 원문 확인 요구사항의 실제 충족률, 실행 보고서 기반 복구율, 추가 AI 호출 비중은 별도 값이다. 근거가 없으면 null이며 일부 요구사항 표본에 대한 지표다. 위임·미구현은 충족으로 계산하지 않는다.

## 기존 정책 및 한계

정상 구현→기존 Python 보정→대역/근사→관계 단순화/선택적 숨김→최소 뼈대와 최종 모델 위임 경로를 재사용한다. 단순화/위임을 실제 구현 완료로 표시하지 않는다. 시작 이미지 단일 전달, 동일 공간 상태 상속, 원문 대사 유지 정책은 변경하지 않았다.

직접 영상 생성은 현재 경로가 프리비즈 소스와 검증된 시작 이미지/에셋 연결을 요구하므로 지원 준비가 완료되지 않은 것으로 기록한다. 실패 작업에서 유료 영상을 자동 제출하지 않는다. 모든 자연어 치수와 행동을 Python이 해석한다고 보장하지 않는다. 핵심 의미가 부족하면 기존 제한된 부분 보완 또는 미해결 상태를 유지한다.

## 검증

- 새 공통 회귀 테스트 20건 통과: 후보 원본 보존, 구·신 스키마 호환, 원문 높이/렌즈, 오빗 수치 생성, 수정 병합 재개, 혼합 오류 실제 복구 연결, 미확정 원격 변경, 동일 호출 차단과 사용량 수집, fallback 판정, 위임 지표 분리, 실제 실패 설계 재사용, 카메라/인물 행동 구분.
- 실제 로컬 Blender: 10초 16:9 남녀 패널 240프레임의 중첩·공간·동작·가림·카메라 검증 통과. 저장된 오류 설계 4개 객체의 보정 후 실제 실행 검증 통과. 추가 AI 호출 없음.
- 실제 프로젝트 최종 전체 회귀: 1,070건 통과·기존 실패 2건(51.91초). 신규 공통 회귀 20건 모두 통과. 기존 에셋 매핑 오류 상세 필드 기대값 및 공통 영상 프롬프트 길이 테스트 2건은 이번 변경 전부터 실패 중이었다.
- 원격 Higgsfield 재렌더 및 유료 최종 영상 생성은 이번 검사에서 실행하지 않았다.

## 수정 파일 절대 경로

- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_adapter_recovery.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_recovery.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/common_scene_adapter.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_direction.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_pipeline.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/relationship_patch.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/spatial_patch.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/validation/previs_diagnostics.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/storage/media_archive.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/previs/test_common_stabilization.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/previs/fixtures/stabilization_real_case.json`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/docs/pipeline/common_stabilization_20261201.md`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/resources/actor_action_audit.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_state.py`

## 로컬 반영 확인

서버 재시작 완료(PID 26284). 127.0.0.1:9000 health=ok, 콘솔 HTTP 200, Higgsfield state=connected 확인. 운영 서버 배포는 수행하지 않았다.
