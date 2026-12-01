# 공통 어댑터·영상 파이프라인 개선 — 2026-11-30

## 적용 범위

기존 정규화·참조 복구·관계 정규화·중첩 보정·카메라 보정·출력 압축·준비 단계 재개를 확장했다. 신규 운영 모듈을 추가하지 않았다. 별도로 변경 중인 AI 호출 추적 코드는 덮어쓰지 않는다.

| 요구 영역 | 적용/재사용 |
|---|---|
| 형식·참조 무결성 | 기존 ID/별칭/원본 객체/환경 대역 복구를 재사용. 소지 대상의 유형을 검사하고 명시된 일반 부착 관계가 있으면 손 소지 필드를 그 관계로 정리. 모호한 정체성은 추측하지 않음. |
| 관계→좌표 처리 순서 | 기존 의미 관계/참조 사전 검사를 유지. 이후 배치·접촉·동작·카메라 및 Blender 재검증을 수행. |
| 중첩·상대좌표 | 기존 최소 이동량 보정 및 종속 객체 재계산/원격 부분 복구를 재사용. |
| 최소 프리비즈 | 기존 착석·탑승·소지 대역과 의미 보존/선택적 숨김 정책 유지. 초기 착석 뒤 나중의 명시적 이동은 허용하며 초기 상태만 해당 이동 전까지 적용. |
| 카메라 | 연속 전환을 거쳐 고정 구도에 도달하는 경우와 고정 유지 구간을 구분. 사용자 원문의 수치 근거가 검증된 경우에만 렌즈/점유율을 고정 제약으로 분류. AI 내부 수치는 보정 가능한 목표로 취급. |
| 지속 상태 | 빠진 좌표·방향은 이전 종료 상태 상속. 같은 동작의 대상 누락은 이전 대상을 상속하되 명시적 null/좌표/변경은 유지. 동일 구간의 순차 동작도 이전 종료점에서 이어짐. |
| 장면/카메라 구분 | 카메라 번호는 새 물리 장면을 뜻하지 않음. sceneId만 바뀐 경우 초기화하지 않음. sceneChangeEvidence가 사용자 원문과 확인되는 경우 물리적 전환을 별도로 전달. |
| 최종 전달 | 초기 상태·유지 상태·허용된 변화·소유권 변경·카메라 정보를 분리. 같은 행동은 카메라 구간 경계만으로 재시작하지 않음. 캐릭터/에셋/음성 ID 기존 계약 유지. |
| 이미지 | 기존 최초 합성 시작 이미지 1장 정책 유지. 중간/종료 이미지나 원본 프리비즈 MP4를 다시 추가하지 않음. 기존 공급사 입력 정책을 변경하지 않음. |
| 압축 | 원본 실행 데이터와 전달 데이터를 분리. 연속성도 모든 압축 단계의 필수 의미 서명에 포함. 중복된 초기 좌표/공통 지침은 기존 객체 표와 공통 규칙을 참조. 최종 전체 길이 검증 유지. |
| 재개/버전 | 실제 실행 라이브러리·검증 코드의 해시를 생성/실행 기록에 저장. 구버전 완료 장면은 현 코드로 읽기 전용 재측정. 원래 편집 영수증 보존. 응답 유실은 동일 operationId를 조회. |
| Python 오류 | 코드가 변경됐고 원격 상태가 확정 실패이며 정상 기능 단계가 아직 완료되지 않은 경우 저장 AI 설계로 1회 재구성. 이전 프로젝트/코드는 보존. 불확실한 호출 또는 부분 완료 장면은 자동으로 덮어쓰지 않음. |
| AI 최소화 | 상태 상속·출력 압축·의미 확인·재검증에 AI 호출 추가 없음. 기존 공통 부분 보완 한도를 재사용. |
| 로그/판정 | 원본, 보정 근거, 새 실행 버전, 재검증 결과 및 원격 원본 영수증 보존. 내부 수치 미달과 사용자 필수 조건을 구분. 미구현 의미를 최종 모델에 위임한 경우 완전 이행으로 기록하지 않음. |

## 검증 근거와 한계

- 저장된 실제 실패 설계를 로컬 Blender에서 10초·240프레임 실행하고 현재 검증 코드로 다시 검사했다. 재측정 과정의 객체 ID·메시 포인터·변환·원래 프레임 유지 및 공간/중첩 통과를 확인했다.
- 기존 영상 입력을 Python으로 재조립한 사례는 사용자 문구·연속성 유지, 추가 AI 호출 0회, 최종 19,508자로 20,000자 한도 내였다. 기능 추가로 이전 17,863자보다 길어졌으며 토큰 절감을 실측한 결과는 아니다.
- 원격 조회/편집 응답 유실은 모의 검증으로 중복 요청 방지를 확인한다. 실제 공급사 재렌더 및 최종 영상의 움직임·에셋·음성 품질은 별도의 생성 검증 대상이다.
- 정보가 부족한 필수 의미 관계는 임의 복원하지 않는다. 실패 프리비즈를 무조건 무시하는 영상 생성 우회는 활성화하지 않았다.
- 단계가 이미 부분 완료된 구버전 Python 프로그램은 전체 삭제/재생성을 자동 수행하지 않는다. 기존 결과와 원격 상태를 먼저 보존·확인한다.

전체 회귀 테스트: 925개 통과, 기존 실패 2개(공통 프롬프트 길이 기준 및 배경 누락 진단 필드 기대값 불일치). 고정 구도 연속 전환 회귀는 해결됨.

## 수정 파일

- [ai_video/video_higgsfield_jutsu/python_backend/contracts/canonical_scene.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/contracts/canonical_scene.py)
- [ai_video/video_higgsfield_jutsu/python_backend/contracts/execution_contract.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/contracts/execution_contract.py)
- [ai_video/video_higgsfield_jutsu/python_backend/contracts/scene_contract.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/contracts/scene_contract.py)
- [ai_video/video_higgsfield_jutsu/python_backend/video/prompts/output_adapter.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/video/prompts/output_adapter.py)
- [ai_video/video_higgsfield_jutsu/python_backend/previs/execution/remote_scene_execution.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/execution/remote_scene_execution.py)
- [ai_video/video_higgsfield_jutsu/python_backend/previs/execution/remote_scene_program.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/execution/remote_scene_program.py)
- [ai_video/video_higgsfield_jutsu/python_backend/previs/planning/common_scene_adapter.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/common_scene_adapter.py)
- [ai_video/video_higgsfield_jutsu/python_backend/previs/planning/execution_requirements.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/execution_requirements.py)
- [ai_video/video_higgsfield_jutsu/python_backend/previs/planning/relationship_adapter.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/relationship_adapter.py)
- [ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_adapter_recovery.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_adapter_recovery.py)
- [ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_direction.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_direction.py)
- [ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_pipeline.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_pipeline.py)
- [ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_reference_adapter.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_reference_adapter.py)
- [ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_state.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_state.py)
- [ai_video/video_higgsfield_jutsu/python_backend/previs/resources/scene_motion.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/resources/scene_motion.py)
- [ai_video/video_higgsfield_jutsu/python_backend/previs/resources/scene_runtime.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/resources/scene_runtime.py)
- [tests/previs/test_camera_policy.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/previs/test_camera_policy.py)
- [tests/previs/test_pipeline_continuity.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/previs/test_pipeline_continuity.py)
- [tests/previs/test_runtime_dependency_recovery.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/previs/test_runtime_dependency_recovery.py)
- [tests/previs/test_semantic_reference_types.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/previs/test_semantic_reference_types.py)
- [tests/video/test_output_adapter.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/video/test_output_adapter.py)
- [tests/video/test_review_budget.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/video/test_review_budget.py)
