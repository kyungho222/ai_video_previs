# 자동 생성 지지면의 음수 Z 좌표 수정 (2026-11-30)

## 실제 원인
로컬 실패 작업 e35c851c-e8ef-4d8d-88a6-c6ae48640a66의 AI 설계는 두 인물과 지상 바닥 세 객체였다. Python이 원문에 누락된 무대를 추가하면서 prop_layout.prop_position에서 무대 윗면을 Z=0으로 맞추기 위해 루트를 -.42 * .4 = -0.168m로 배치했다. 이 값이 그대로 최종 계약 검사 subjects[3].position[2]에서 차단됐다. AI 원본 음수 위치가 원인이 아니었다.

## 수정
- Python 생성 소품의 기준점을 지상에 둔다. 무대를 땅속으로 묻어 접지를 맞추는 배치를 제거했다.
- 기존 지지면 계산(support_top)과 상태 복원(resolve_scene_state)을 재사용한다. 자동 추가된 표면에 서거나 공연한다는 원문 근거가 있고 발 위치가 지지면 범위에 들어갈 때 초기 지지를 복원한다.
- 대상이 불명확하거나, 기존 지지가 있거나, 최초 비행·추락·착석 등 다른 상태가 있는 경우 임의로 덮어쓰지 않는다. 배경용 표면만 언급된 경우 지지를 만들지 않는다.
- 초기 지지는 entire 바인딩으로 만들지 않는다. 인물 X/Y·ID·동작 순서·시간은 유지하며 지지 높이와 관련 트랙을 기존 어댑터에서 계산한다. 소품/관계/카메라와 실행 검증은 기존 후속 경로를 사용한다.
- 지상 검증 기준을 완화하지 않았고 추가 AI 호출도 없다. generatedSupports에 원문 근거, 적용 관계, 모호하여 제외한 대상과 아직 실행이 확인되지 않았다는 상태를 보관한다.

## 재현 검증
실패 작업의 저장 설계를 재사용한 10초 16:9 로컬 Blender 실행에서 무대 루트 Z=0, 두 인물 발 기준 Z=0.168m가 됐다. 240프레임의 공간/중첩/카메라/가시성 검사는 통과했다. 카메라 접근 문구가 객체 접근 동작 후보로도 추출되는 기존 상호작용 경고는 별개로 남았으며 이번 작업에서 전체 검증 완료로 주장하지 않는다. 실제 신규 AI 설계 요청, 원격 수정·렌더 또는 최종 영상 생성은 실행하지 않았다.

기존 전체 회귀 검사 중 공통 영상 지침 길이와 missingAssets 필드 기대값 관련 실패 2개는 별도로 유지된다.

## 수정 파일 경로
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/prop_layout.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_state.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/common_scene_adapter.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/previs/test_generated_support_ground.py`
