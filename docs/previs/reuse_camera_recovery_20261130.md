# 기존 설계 재사용·카메라 자동 복구 개선

검증일: 2026-12-01 (작업 시작 2026-11-30)

## 카메라
기존 camera_framing_policy/camera_framing_result를 유지한다. 전환 구간과 최종 도달 구도는 기존 시간별 판정에 따라 측정하며, 개별 대상과 전체 경계를 모두 재검증한다.

- 고정 촬영은 실제 평가된 구간 전체의 대상 경계로 중심점·거리·방향을 다시 계산한다. 사용자 지정 렌즈를 유지하면서도 잘못된 카메라 위치를 복구한다.
- 동적 촬영은 렌즈의 최소 보정 후에도 미충족한 구간에 실제 크기 기반 위치·시선을 재계산한다. 연결된 연속 구간만 보간하며 실패한 연결은 미해결로 기록한다.
- 인물 루트와 제스처·소지 애니메이션을 카메라에 맞춰 다시 작성하지 않는다. 정상 컷과 다른 객체는 재사용한다.
- 복구 후 실제 카메라 위치·시선·렌즈를 다시 추출해 이전 target 캐시가 최종 영상 자료에 남지 않게 한다.
- AI 공간 부분 보완도 카메라 단독 오류에서는 카메라 필드만 허용한다. 촬영 대상 제거/교체와 사용자 필수 렌즈 변경은 거부한다.

## 설계와 수정 요청
- 저장된 크기·좌표·방향을 그대로 상속하지 않고 유한성·계약 범위·인체 비율을 검사한다. 최초 시점의 카메라를 기준으로 명시된 좌우 배치와의 충돌도 검사한다.
- 현재 카메라 각도가 바뀌었다는 이유로 최초 객체 배치를 다시 강제하지 않는다. 원래 기준 카메라를 재사용한다.
- 의미 설계가 있는 작업은 기존 Python 변환 경로를 유지한다. 명확한 카메라 변경은 Python에서 적용한다.
- 의미 설계가 없는 이전 작업도 저장된 실행 장면과 설계가 있고 영상 길이가 같으면 명확한 카메라 변경을 AI 없이 적용한다. 기존 동작과 객체 상태는 유지한다.
- AI 수정 요청은 request를 한 번만 전송한다. 일반 수정에는 이전 대화를 보내지 않고, 취소/되돌리기처럼 이력이 필요한 경우 이전 사용자 요청 최대 2개만 선택한다.
- 대상 객체와 카메라/소품/관계 의존성으로 수정 범위를 선택한다. 범위가 불명확하면 필요한 기존 설계를 보존하며 임의로 정보를 잘라내지 않는다.
- 의미 부분 보완은 선택한 객체·구간만 전달한다. 이전 실행 JSON 경로도 선택된 구간 변경을 서버에서 병합한다. 지정하지 않은 대상·카메라·동작 채널과 상태는 유지한다.
- 원본 AI 응답, 병합 결과, 범위 및 geometryReuse의 거부 근거를 별도 작업 데이터에 남긴다.

## 필수 객체와 최초 상태
- 문서/종이와 펜을 기존 공통 소품 카탈로그의 최소 형상으로 표현한다. 단순한 정보/참고자료라는 언급만으로 종이 객체를 추가하지 않는다.
- 각자 소지한다는 명시적 조건은 별도 휴대 소품 수량과 연결한다. 소유자가 명확한 경우에만 기본 손과 소지 상태를 복원한다.
- 최초 착석은 별도 initialPosture로 복원하고, 이후 이동/자세 변경이 시작되면 종료한다. 설명에만 있는 초기 상대 배치는 기존 관계 엔진으로 보정한다.
- 배경 이미지의 외형 참조와 실행 가능한 독립 객체를 동일시하지 않는다. 이미 모델링된 객체는 재사용한다.
- 수치 복구 fallback에서도 유효한 heldBy/heldHand 및 initialPosture가 유실되지 않게 한다.
- 소유자나 정밀 관계가 불명확한 표현은 추측하지 않고 최종 영상에 구체화할 정보로 전달한다.

## 대사와 기존 정책
괄호 지문/전각 괄호/Markdown이 있는 `발언자: (지문) "대사"`도 원문으로 추출한다. 발언 주체와 순서를 독립적으로 저장하고, 첫 생성의 의미 설계 대사가 누락되거나 잘못되면 주체·구간이 확실한 경우 원문으로 복원한다. 구간이 불명확하면 원문은 보존하되 시간을 임의로 배정하지 않는다. 설정 길이보다 대사 분량이 길면 경고하고 대사를 삭제/축약하지 않는다.

시작 이미지 단일 전달 및 동일 공간의 상태 연속성 정책은 유지한다. 미해결 세부 표현은 구현 완료로 간주하지 않는다. 유료 영상 생성이나 공급사 원격 프로젝트 변경은 수행하지 않았다.

## 검증
- 실제 Blender: 고정 카메라 중간 구간을 의도적으로 크게 틀어 기존 복구 실패를 재현한 후 복구. 명시 렌즈·앞뒤 정상 컷·72프레임 인물 위치 동일성을 확인.
- 남녀 패널, 테이블, 자료 2개, 여성의 펜: 10초/16:9, 추가 장면 설계 AI 호출 0회. 로컬 Blender 240프레임에서 공간·중첩·가시성·카메라·동작 검사 모두 통과.
- 관련 회귀 테스트 87개 및 카메라 AI 부분 보완 보호/복구 예산 테스트 40개 통과.
- 전체 회귀 결과는 아래 최종 검증 기록에 기재한다. 기존 실패 2개(에셋 오류 정보 예상값, 공통 프롬프트 길이 예상값)는 이번 변경과 별도로 남아 있다.

## 수정 파일 절대 경로
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_revision.py
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scenario/production_plan.py
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/common_scene_adapter.py
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_pipeline.py
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/resources/scene_runtime.py
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/object_union.py
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/resources/scene_props.py
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/prop_layout.py
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/contracts/requirement_ledger.py
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/previs/test_reuse_camera_recovery.py
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/previs/test_previs_revision_prompt.py
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/docs/previs/reuse_camera_recovery_20261130.md
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/contracts/scene_contract.py
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/previs/test_semantic_compilation.py
- C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/spatial_patch.py

## 최종 검증 기록
- 스테이징 전체 테스트: 1050개 통과, 위 기존 실패 2개 유지.
- 실제 프로젝트 최종 전체 테스트: **1050개 통과**, 기존 실패 2개 유지. 로컬 서버 재시작 후 health 정상, 콘솔 200 및 Higgsfield 연결 상태 확인.
