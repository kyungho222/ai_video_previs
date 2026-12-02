# 환경 및 지지 객체 보호

2026-12-02. 우선 수정 항목 ③. 승인된 action.target, camera.focus, speak, intent, azimuth/end_azimuth 규격을 유지하고 기존 공통 모듈 안에서 개선했다. 별도의 AI 호출과 MP4 재생성은 수행하지 않았다.

## 형상과 축

- 바닥·지면·도로·지형·천장은 XY가 면의 범위이고 Z가 두께인 박스형 프록시를 사용한다.
- 벽은 XZ 면과 Y 두께를 사용한다.
- 실내 환경은 바닥과 뒤 벽을 가진 열린 구성으로 표현한다. 공간 전체를 하나의 꽉 찬 큐브로 만들지 않는다.
- 알려진 소품 catalog 형상은 우선 유지한다. 기본 형상과 선언된 shape가 다른 환경 객체는 실제 박스형 프록시와 선언을 맞춘다.
- 환경 유형과 축 오류가 명확할 때만 얇은 축을 교환한다. 임의로 전체 크기를 줄이거나 세계 좌표·yaw를 바꾸지 않는다. label에 명시된 비표준 수직 방향은 보존한다.
- 환경 유형은 기존 label/catalog 식별 기능을 확장해 판단한다. 인식되지 않거나 모호한 임의 환경의 의미·형상을 완전히 추론하는 기능은 아니다.

## 통일한 보호 기준

실행 설계에 서버 소유 spatialContext를 추가해 지지·공간 관계의 객체 ID, 종류, 범위와 기준 좌표계를 런타임까지 보존한다. 이 필드는 AI 반환 Schema에 추가하지 않는다.

기존 scene_visibility_roles가 실행 준비와 런타임 양쪽에서 다음을 판단한다.

- 주요 객체, 촬영 대상, 행동 주체·상대, 최초 facingTarget.
- 바닥·무대·벽 등 구조적 환경.
- supported_by와 다른 공간 관계에 연결된 객체.
- 보호 사유와 이동 제한 대상.

관계·지지에 연결된 객체는 배경 이동과 런타임 숨김에서 보호한다. 구조적 환경은 숨기지 않는다. 아무 관계나 촬영·행동 의미가 없는 보조 장식만 기존 조건에 따라 숨길 수 있고, 이후 가시성을 다시 검사한다.

관계가 없는 배경 벽의 기존 제한적 위치 보정은 유지한다. 이 경우에도 기존 겹침·좌표 한도 안에서만 조정한다. 구조물 숨김 금지와 무관계 배경의 제한 이동은 서로 다른 허용 작업이다.

보호 객체가 계속 가리면 객체를 숨겨 성공으로 위장하지 않는다. 남은 가림·지지 오류를 검증 결과와 기존 경고에 남긴다. 경고 후 영상 완성을 허용하는 기존 렌더 정책은 변경하지 않았다.

## 의존 상태 재계산

1. 기본 형상 및 명백한 축 오류를 교정한다.
2. 기존 공간 관계 보정과 의존 자세 재계산을 수행한다.
3. 지지 관계는 부모부터 처리한다. 예를 들어 바닥 위 무대를 먼저 올린 뒤 그 위 인물의 높이를 계산한다.
4. 접촉 기준은 의자 등받이가 아니라 좌석, 방 전체 높이가 아니라 바닥, 무대의 실제 상단 부품이다.
5. 보정된 위치로 최초 방향을 다시 계산한다.
6. 동작 샘플러의 실제 root 상태로 지지면 높이·발판 범위를 재검사한다. vocal/gesture endpoint를 실제 root 위치로 오인하지 않는다.
7. 보정된 전체 설계를 기존 Blender 빌더에 전달한다. 객체 키를 구성한 뒤 선택된 focus의 실제 geometry로 카메라를 계산한다. 카메라 바닥 여유 계산도 같은 실제 지지면을 사용한다.

순환 지지, 이동·비평면 지지, 확인할 수 없는 형상, 발판 이탈, 좌석과 지지 선언 충돌은 미확정 또는 실패로 기록한다. 기존 초기 착석을 임의로 다른 지지면에 옮기지 않는다. 지지 관계가 있다는 이유로 실행할 수 없는 상태를 검증 성공으로 처리하지 않는다.

카메라의 명시적 azimuth/end_azimuth를 새로 해석하거나 구도를 임의 변경하지 않는다. 실제 메시 기준 프레이밍·거리 계산과 사용자 카메라 방향 의미의 재설계는 구분한다.

## 실제 실행 상태 재검증

기존 screenComposition 측정에 실제 지지 부품의 높이·회전된 발판 영역·평면 여부와 Pelvis 좌표를 추가했다. 최종 보정·가림 처리 이후 이 측정으로 다음을 검사한다.

- 보호 객체의 render visibility 유지. 화면 밖에 있다는 이유로 실패시키지 않는다.
- 서 있는 객체의 root/base와 지지면 접지.
- 착석 시 실제 Pelvis와 좌석 접촉.
- 회전된 발판 안의 접촉 위치.
- 초기 또는 전체 구간의 공간 관계 방향.
- 측정 누락과 검증 불가 상태. 표본이 없으면 성공으로 처리하지 않는다.

점프·비행·넘어짐·누움은 일반 정지 접지와 구분한다. 전체 물리 엔진, 관절의 모든 충돌, 경사진 임의 지형, 모든 시점의 무손실 검증을 구현한 것은 아니다. 기존 경계·중간 시점 표본으로 검증한다.

결과는 runtimeValidation.environment에 포함하고 전체 declarativeValidation.passed에도 반영한다. 보호 이유, protectedOccluders, 형상 교정 전후, 지지 재검증은 기존 sceneState·serverSceneCorrection·작업 로그로 확인할 수 있다.

## 실패 데이터 비교

| 기존 작업 | 교정 결과 | 유지한 정보 |
|---|---|---|
| 38b0bb5c | studio_floor 크기 [10,0.1,10] → [10,10,0.1], 인물의 발 기준 높이 0 → 0.1 | 객체 ID, XY 관계, 행동·대상·시간, 촬영 대상 |
| fb2f9e2c | 벽 [10,4,0.2] → [10,0.2,4], 기존 앞쪽 관계 보정으로 인물 Y 2.6 → 0.7 | 앞쪽 관계의 의미, X 배치, 행동·시간·촬영 대상 |
| 7dd4c36c | 무대 형상은 유지하고 런타임 숨김 대상에서 제외 | 기존 무대 높이 계산과 ②의 단독 클로즈업 교정 |

이는 로컬 실행 설계 비교다. 원래 저장된 MP4의 바닥 숨김 표본은 새 검증에서 실패로 검출됐다. 수정된 MP4를 생성해 시각적으로 통과했다고 주장하지 않는다.

## 검증

관련 로컬 테스트 119개 통과. 환경 보호 27개와 기존 ①·②·길이·진단 전송 회귀 92개를 함께 실행했다. 런타임 함수의 숨김·재검사 및 실제 좌석 부품 선택은 Blender API 대역을 사용한 로컬 테스트로 확인했다.

기존 실패 3건의 설계를 서버 소유 원격 Python 코드로 조립해 로컬 문법 컴파일과 256 KiB 제한도 확인했다. 외부 AI·원격 Blender·새 MP4 호출은 하지 않았다. 동일 시나리오 실제 MP4 종합 검증은 주요 수정사항 적용 후 단계로 남아 있다.

## 수정 파일

- [resources/scene_props.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/resources/scene_props.py): 환경 형상·유형, 지지 부품과 형상 경계.
- [scene_correction.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scene_correction.py): 기본 프록시와 명확한 축 교정.
- [scene_contract.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scene_contract.py), [common_scene_adapter.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/common_scene_adapter.py): 서버 소유 공간 관계 전달과 실행 전 재검증.
- [scene_state.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scene_state.py): 지지 의존 순서·접지·순환·좌석 충돌 처리.
- [resources/scene_visibility_policy.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/resources/scene_visibility_policy.py), [scene_background.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scene_background.py): 공통 보호 기준과 실제 표본 검증.
- [resources/scene_runtime.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/resources/scene_runtime.py): 실제 지지면 측정·카메라 지지면 계산·최종 검증 연결.
- [previs/adaptation.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/adaptation.py), [previs/policy.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/policy.py): 기존 진단·로그 및 환경 축 지침.
