# 행동 상대와 카메라 촬영 대상 분리

2026-12-02. 승인된 최초 상태 수정은 유지하고, 기존 의미 설계 Schema·실행 컴파일러·카메라 focus 기능을 연결했다. 신규 운영 모듈과 시나리오별 예외 처리는 추가하지 않았다.

## 최초 상태 추가 확인

### 다중 객체 초기 자세

구조화된 initialState는 객체 ID별로 적용된다. 2·3·7인 혼합 초기 자세 및 복수 인물의 초기 착석을 로컬 샘플러로 확인했다. 기존 구현으로 충족되어 추가 운영 코드 변경은 하지 않았다.

### 몸 방향과 머리 방향

현재 facingTarget은 root, 즉 몸 전체의 최초 yaw를 설정한다. Head/Nose는 root 회전을 상속하며 독립적인 머리·눈동자 응시 채널은 없다. 몸을 유지하면서 머리만 상대를 보는 동작은 아직 지원하지 않는다. 이번 촬영 대상 분리 범위에서 새 머리 리그나 응시 기능은 추가하지 않았다.

### 위치와 방향 보정 이후 카메라

초기 위치·지지면 보정과 최초 방향 계산은 서버의 실행 준비 단계에서 끝난다. 보정된 데이터가 기존 Blender 빌더로 전달되고, 객체 애니메이션 키를 만든 뒤 카메라를 구성한다. 카메라는 지정된 focus의 실제 평가 geometry를 사용한다. 이 경로의 순서와 전달 값은 로컬 컴파일 검증으로 확인했다.

다만 의미 변환에서 확정한 camera.azimuth 자체를 이후 root yaw 보정에 맞춰 새로 해석하는 것은 아니다. 실제 메시 기준 거리·프레이밍 계산과, 수정된 몸 방향을 기준으로 한 정면 각도 재계산은 구분해야 한다. 후자의 일반적인 재연결은 이번 수정의 충족 항목으로 주장하지 않는다.

별도의 후속 camera-facing turn 보정은 카메라 생성 이후 실행되며, 이때는 투영을 재측정한다. 모든 카메라를 다시 생성하는 일반적인 후속 보정 루프는 아니다. 이 한계는 이번 단계에서 변경하지 않았다.

### AI가 초기 상태를 누락할 때

- initialState 전체 생략: 로컬 호환 Schema가 허용하며 기존 자세·yaw를 유지한다.
- initialState 안의 facingTarget 생략: 기존 nullable 보완이 null을 채운다.
- 위 두 누락만으로는 추가 AI 보완을 호출하지 않는다.
- 대상 ID 오류나 동일 위치는 앞선 수정의 미확정 진단으로 남긴다.

원문에 마주보기 요청이 있어도 AI가 그 의미를 initialState/행동에 전혀 담지 않으면 원문만으로 자동 복구하는 기능까지 보장되는 것은 아니다. 새로운 자연어 해석이나 AI 단계를 이번에 추가하지 않았다.

### 지속 응시와 최초 방향

initialState.facingTarget은 일회성 시작 방향이다. 상대가 이후 이동해도 자동으로 따라 돌지 않는다. 이후 turn.target은 해당 turn 구간에 상대 위치를 기준으로 회전하고, 종료 후에는 그 방향을 유지한다. 머리만의 지속 응시·무기한 추적 계약은 없다. 로컬 시간별 샘플러로 이 구분을 확인했으며 기존 구현을 유지했다.

## 이번 수정의 전달 계약

~~~json
{
  "actions": [
    {"subject": "person_1", "action": "handshake", "target": "person_2"},
    {"subject": "person_2", "action": "handshake", "target": "person_1"}
  ],
  "camera": {
    "focus": ["person_1"],
    "framing": "close"
  }
}
~~~

위 JSON은 관계를 설명하는 일부 필드 예시다. 실제 요청에는 기존 Schema의 위치·시간 비중·카메라 등 다른 필드도 포함한다.

actions[].target은 행동 상대이고 camera.focus는 촬영 대상이다. 예시에서는 두 사람의 악수를 모두 실행하면서 첫 인물만 촬영한다. 단독 촬영을 위해 행동을 삭제하거나 target을 바꾸지 않는다.

### 선택 우선순위

1. 유효한 명시적 camera.focus를 그대로 실행한다. 행동 주체·상대·관찰자·소품을 자동 추가하지 않는다.
2. focus가 없거나 null이고, 원문 인용이 확인된 단독 클로즈업 requirement가 한 인물을 지정하면 그 ID를 재사용한다. 명시적 focus와 충돌하는 요구사항을 임의로 덮어쓰지 않는다.
3. 그 외에는 기존 scope 기반 파생 선택을 유지한다. 이 경로는 legacy_derived로 구분해 기록한다.

새 AI wire Schema에는 nullable focus를 요구하며, 예전 의미 설계에는 필드가 없어도 된다. 알 수 없는 ID·중복 ID·빈 목록은 카메라 필드 오류로 수집한다. 기존 로컬 복구 경로와 오류 기록은 유지하고, 촬영 대상 보정을 위한 별도 AI 호출은 추가하지 않는다.

### 정면과 고정 그룹 샷

명시적인 촬영 대상이 있으면 기본 정면의 기준도 그 촬영 대상에서 가져온다. 행동 주체가 바뀌었다는 이유로 다른 인물의 yaw를 카메라 기준으로 사용하지 않는다. 고정 그룹 샷은 같은 순서의 focus 목록과 설정을 유지하도록 안내한다. 원문 근거가 있는 명시적 카메라 각도는 유지한다.

### 검증과 진단

반응 샷 등에서 원래 화면 밖으로 설계된 발화자를 action_off_camera 오류로 처리하지 않도록 했다. 원래 촬영해야 하는 인물이 빠지면 기존 action_off_camera와 camera_instruction_changed 검사는 계속 작동한다. 행동 존재·순서·시간 비교도 유지한다. 전체 의미 상태를 자동으로 matched로 올리지는 않는다.

sceneAdapter.cameraTargets 및 기존 previsDiagnostics 안의 sceneAdapter에서 다음을 확인할 수 있다.

- shot, sourceBeat, start/end
- source: explicit, source_requirement, legacy_derived
- focus: 실제 촬영 대상
- actionSubjects, actionTargets: 행동 주체와 상대
- offCameraSubjects: 화면 밖에서 실행되는 행동 주체

작업 로그에도 previs-camera-targets로 같은 선택 정보를 남긴다.

## 로컬 회귀 검증

선정한 테스트 92개가 통과했다. 최초 상태·추가 확인 26개, 카메라 분리 25개, 기존 길이·진단 전송 41개다. 전체 저장소 테스트 통과를 의미하지 않는다. 이전에 확인된 일부 테스트의 모듈 경로 문제는 이번 범위에서 수정하지 않았다.

주요 확인 내용:

- 행동 상대와 다른 단독 촬영·반응 샷·소품 촬영.
- 양쪽 인물의 악수 track과 target을 유지하면서 한 명만 클로즈업.
- 고정 그룹 샷에서 발화자 변경 후에도 카메라 설정 유지.
- 도입 촬영 대상 보존 및 0초 행동 시작.
- 원문 근거가 있는 단독 클로즈업 대상 보완, 근거 없는 추정 금지.
- focus 누락·null 호환 및 잘못된 focus의 기존 로컬 복구.
- 기존 설계 호출에서 focus/target 보존과 추가 호출 없음.
- 보정된 위치·yaw·focus의 서버 소유 Blender 코드 전달 및 로컬 문법 컴파일.
- 정상 보관 작업 38b0bb5c, fb2f9e2c의 실행 데이터 유지.
- 실패 보관 작업 7dd4c36c의 0.5~7.5초 촬영 대상을 man+mic에서 man으로 변경하고 나머지 실행 데이터 유지.

마지막 사례의 원본은 mic를 hold 동작의 주체로 배정했다. 이 원본 행동 의미 자체를 이번에 수정한 것은 아니다. 단독 클로즈업에 mic가 자동 추가되던 경로를 분리했으며, 원본 객체·행동·대상 연결은 보존했다.

별도의 AI 요청, 원격 Blender 실행, MP4 재생성은 수행하지 않았다. 주요 수정 항목 완료 후 동일 시나리오로 실제 프리비즈 MP4를 생성하고 시간대별 자세·방향·상호작용·촬영 대상·구도·연속성을 종합 검증하는 단계는 남아 있다.

## 수정 위치

- [scene_direction.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scene_direction.py): 의미 설계의 nullable focus, 참조 검사, 실행 대상 분리 및 진단.
- [scene_intent.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scene_intent.py): 촬영 대상 기준 정면, 원문 연결 requirement 재사용, 의도된 화면 밖 행동 검증.
- [previs/policy.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/policy.py): 행동 대상과 촬영 대상의 분리 지침.
- [previs/adaptation.py](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/adaptation.py): 기존 어댑터 진단·로그에 촬영 대상 선택 기록.

운영 코드 변경은 위 기존 모듈 안에서 수행했다. 테스트는 로컬 tests/previs 아래 파일로 관리한다.
