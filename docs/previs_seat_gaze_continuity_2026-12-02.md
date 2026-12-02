# 1번 상태 유지 보완 / 2번 실제 영상 검증

2026-12-02. 이번 변경은 최초 착석·root 유지·몸/머리 방향 분리 및 그 이후 기존 카메라 유지에 한정한다. 2번 focus 선택 로직과 3번 이후 환경 형상·보호 기능은 추가 변경하지 않았다. 기존 환경 테스트는 회귀 확인에만 사용했다.

## 1. 실제 영상에서 확인한 문제와 수정

최근 기존 MP4 `cd9d8b2d`의 0·2·4·6·9초 프레임을 다시 확인했다. 인물과 의자 위치가 분리되고, 듣는 인물이 내려가며, 머리만 상대를 보는 동작은 표현되지 않았다. `52878641`은 한 사람의 정지 장면이라 이 문제나 2번의 검증 사례가 아니다. 기존 영상 자체는 수정하지 않았다.

|항목|원인|이번 변경|검증 범위|
|---|---|---|---|
|최초 착석과 의자 일치|initialState.sitting만으로는 기존 sit 보정 경로에 진입하지 않음|유일한 supported_by 좌석이 명시된 경우 기존 sit 보정으로 연결. 좌석이 불명확하면 임의 선택하지 않음|1·2·4인, 최근 실패 원본 AI 반환의 재변환|
|착석 높이|초기 착석 자세와 root/좌석 표면 계산 분리|기존 .51×actorScale 골반 높이와 기존 좌석 높이 보정 재사용|좌석 표면과 root+.51 일치|
|idle root 위치·높이|idle의 position/yaw를 이동 종점으로 보간|실행 준비 단계에서 이전 root 상속, 공통 샘플러에서도 idle을 이동으로 사용하지 않음|구간 내부/경계/종료, 발화 병행|
|위치 보정 후 의자 이탈|인물만 공간 관계 보정으로 이동|초기 점유 좌석을 같은 배치 단위로 보정 후 기존 sit 재계산과 관계 재검증. 명시적 좌석 이동 제한은 준수|최근 실패 데이터, 좌석 이동 lock 충돌|
|몸/머리 구분|turn 하나로 root yaw만 회전|기존 turn에 nullable bodyPart=head/body, tracking=once/continuous 추가. head는 gaze 채널에서 실행|AI adapter→compile→bounded recovery→샘플→머리/코 프록시 키 적용|
|일회성/지속 응시|명시 구분 부족|initialState.facingTarget은 기존 일회성 몸 방향. turn tracking=once는 시작 시 대상 위치 방향으로 설정, continuous는 해당 구간 동안 추적. 구간 끝에서는 방향 유지|움직이는 상대, 발화 병행, 구간 이후 고정|
|자세/방향 이후 카메라|머리 yaw가 다음 몸 방향 카메라 기본값으로 전파될 가능성; 첫 cut과 동일 continuous 카드를 다른 고정 샷으로 fitting|머리 yaw를 몸 방향 이력에서 제외. 동일 설정의 연속 locked 카드는 선행 cut과 같은 전체 구간 fitting 사용. 후속 명시 cut/구도 변경은 분리|고정 샷 그룹 경계, 이후 정면 각도, 기존 focus 회귀|

### 최근 실패 데이터 재변환 수치

같은 `rawSceneDirection`을 현재 어댑터로 재변환했다. AI를 재호출하거나 원본 반환값을 고쳐 넣지 않았다.

- 검사 시간: 0, 2.5, 5, 7.5, 9.958초.
- 남성 root: 모든 시간 `[0.6, 0.975, 0]`. 여성 root: `[-0.5, 0.975, 0]`.
- 두 의자의 XY가 해당 인물과 일치하고 골반 높이 .51m와 좌석 표면이 일치한다. 기존 .5→0으로 내려가는 보간이 제거됐다.
- 기존 공간 관계 보정에 따라 의자도 남성 `[+.1,+.975]`, 여성 `[0,+.975]`만큼 함께 이동했다. 이 보정은 사용자의 잘못 해석된 공간 관계를 교정했다는 뜻은 아니다.
- 기존 세 카메라 구간은 모두 동일한 고정 fitting 그룹 `[0,1,2]`에 속한다. focus는 기존 `man,woman` 그대로다.
- **원본 AI는 몸의 facingTarget을 table로 반환했고 머리 회전 행동을 반환하지 않았다.** 따라서 같은 원본을 재변환해도 몸은 table 방향으로 유지되며, 누락된 머리 회전이 자동 복원되는 것은 아니다. 새로운 규격으로 반환된 head turn 실행은 별도의 구조화된 로컬 입력으로 검증했다. 원본 결과의 모든 의도 문제가 해결됐다고 판단하지 않는다.

### 규격과 한계

```json
{"subject":"person_1","action":"turn","target":"person_2","bodyPart":"head","tracking":"continuous","position":[0,0,0],"yaw":0,"role":"performer"}
```

기존 action.target, speak, intent, camera.focus, azimuth/end_azimuth를 유지한다. 새 두 필드는 nullable이며 예전 데이터에는 없어도 된다. 새 wire schema에는 포함되고 기존 nullable 보완 경로를 사용한다. 몸 회전의 기존 null tracking 동작은 호환성을 유지한다.

머리 회전은 yaw만 표현한다. ±85도를 넘으면 몸을 임의 회전하지 않고 headApproximate=true로 기록한다. 눈동자·정밀 목 관절·고개 상하 움직임은 구현하지 않았다. 예약 대상 camera를 향한 head-only 회전은 headUnverified=true로 남기며 기존 몸 전체 faceCamera 보정으로 바꾸지 않는다. 일반 객체 ID를 향한 머리 응시가 이번 구현 대상이다. 실제 머리 world yaw와 샘플 상태는 기존 실행 진단에 포함된다.

## 2. 행동 상대와 카메라 촬영 대상 분리

focus의 선택/추가 로직은 수정하지 않았다. 기존 로컬 테스트 25개는 계속 통과한다.

|요청 검증 항목|로컬 데이터/테스트|이번 두 MP4에서 실제 확인|
|---|---|---|
|상호작용 중 특정 인물 단독 촬영|통과|해당 구간 없음|
|행동 상대를 focus에 자동 추가하지 않음|통과; 원본 5개 재변환에서도 focus 전후 동일|단독 focus 사례가 없어 판단 불가|
|화면 밖 발화자의 행동 유지|통과|해당 구간 없음|
|발화자와 촬영 대상이 다른 반응 샷|통과|해당 구간 없음|
|카메라 전환 후 객체 상태 유지|로컬 회귀 통과|수정 전 착석 MP4의 idle root 문제는 1번에서 확인·보완. 수정 후 MP4는 미생성|

따라서 **2번 실영상 검증은 미완료**다. 기존 영상 두 개로 단독 촬영/반응 샷까지 통과했다고 보고하지 않는다. 이 이유로 focus 로직에 추가 수정을 하지 않았다.

## 수정 파일과 검증

- `scene_relations.py`: 최초 착석을 기존 sit에 연결하고 점유 좌석 배치 재계산.
- `scene_state.py`: 좌석 XY 및 idle root 상속. gaze는 몸 초기 방향 변경에서 제외.
- `scene_contract.py`, `scene_direction.py`, `canonical_scene.py`: head/tracking 필드와 gaze 채널의 유효한 데이터 전달 및 복구.
- `scene_intent.py`: 머리 회전을 몸 방향/몸 전체 camera-facing으로 해석하지 않음. focus 로직 유지.
- `resources/scene_motion.py`: idle 고정, head/body turn 추적 수명, 고정 카메라 구간 계산.
- `resources/scene_runtime.py`: 기존 Head/Nose에 독립 yaw 키 적용, 고정 카메라 fitting 재사용, 머리 측정 진단.
- `previs/policy.py`: 기존 설계 호출에 새 의미 규격과 idle 보존 규칙 전달.
- 기존 로컬 테스트 2개 파일 보완. 신규 production 모듈 없음.

로컬 회귀 **134 passed**. 전체 저장소 테스트를 모두 실행한 결과는 아니다. 실행 중 Python 3.14/Pydantic V1 관련 기존 라이브러리 경고가 있었으며 테스트 실패는 없었다. 기존 원본 5개에 대해 Blender 전달 코드 구문 및 UTF-8 256KiB 한도를 확인했다. `52878641`의 원본에는 기존 unsupported camera.timingEvidence가 있어 원본 재변환 오류를 그대로 기록하고, 번들 검사는 저장된 sceneDesign을 사용했다.

외부 AI 호출 0회, 원격 씬 호출 0회, MP4 재생성 0회. 서버 재시작은 수행하지 않았다. **수정 후 실제 렌더링 결과 및 2번의 단독 촬영·반응 샷 검증은 후속 실제 MP4 검증에 남아 있다.**

측정값과 입력 출처: [로컬 재변환 JSON](previs_seat_gaze_continuity_2026-12-02.local.json).
