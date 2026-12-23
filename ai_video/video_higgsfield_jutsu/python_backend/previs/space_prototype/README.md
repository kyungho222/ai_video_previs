# 공간 중심 프리비즈 프로토타입

하나의 배경 공간을 먼저 확정하고 그 위에서 인물과 카메라를 연출한다. 첨부 자료를 분석한 첫 실행 예제는 [거실](examples/living_room.json)이다. 공간 구조와 대략적인 미터 단위 치수는 수동 주석으로 작성했다. `evidence`는 사진에서 확인한 요소와 추론한 요소를 구분한다. 여러 샷과 클립은 같은 공간 해시와 연결 상태를 공유한다. [배경·캐릭터·동작·카메라 참고 자료](references/README.md)

## 기존 경로 조사

- [구조화 장면 설계](../planning.py)는 Gemma에 `direction_wire_schema()`를 전달한다. 모델이 생성한 장면 비트와 행동, 방향, 대상 ID를 확인한 뒤 실행 데이터로 바꾼다.
- [워커 초안](../previs_workers.py)은 AI 응답으로 인물과 카메라의 Blender Python 함수를 받는다. 이 경로에서 관절, 발 디딤, 키프레임 수준의 요구가 들어간다.
- [실행 계약](../../scene/scene_contract.py), [동작 샘플링](../../resources/scene_motion.py), [기존 Blender 컴파일러](../compiler.py)를 재사용했다. 새 입력은 행동 이름, 화자와 별개인 실행 객체 ID, 위치 마크 또는 대상 ID, 시간과 의도다. 좌표와 경로는 프로토타입이 계산한다.
- 프로토타입은 운영 API, 잡 저장소와 영상 공급자 어댑터 밖에서 독립 실행된다.

세트를 먼저 만들고 같은 형상을 여러 카메라가 공유하는 방식은 [Higgsfield 3D Jutsu](https://higgsfield.ai/blog/higgsfield-3d-jutsu)를 참고했다. 로컬 렌더는 Blender 백그라운드 실행을 사용한다. [Blender 명령줄 렌더링](https://docs.blender.org/manual/en/latest/advanced/command_line/render.html)

## 실행

저장소 루트에서 Python, Blender, FFmpeg를 사용한다. `--blender`를 생략하면 배치·경로 검증과 영상 제출 프롬프트 초안까지 실행된다.

```powershell
$prototype = 'ai_video/video_higgsfield_jutsu/python_backend/previs/space_prototype'
python -m ai_video.video_higgsfield_jutsu.python_backend.previs.space_prototype.pipeline `
  "$prototype/examples/living_room.json" ai_video/runtime/space-prototype/living-room `
  --blender 'C:/Program Files/Blender Foundation/Blender 5.2/blender.exe' --compare
```

- `01_input.json`에 공간 요구 추출, 행동·타이밍 설계, 카메라 설계용 요청 데이터를 둔다. 행동 스키마는 구현 가능한 동작의 목록을 참고로 제공하며 새로운 행동 이름과 연출 의도를 받을 수 있다. 이번 예제는 수동으로 확인한 `selections`를 사용한다.
- `02_space`부터 `09_direction_validation`까지 공간, 배치, 선택, 동작 결과, 경로, 카메라와 발화 검증을 JSON으로 저장한다. 같은 출력 디렉터리에서 입력 해시가 일치하는 단계는 재사용한다. `--space <확정 공간 JSON>`으로 같은 장소를 다른 시나리오에도 사용할 수 있다. 특정 단계부터 강제 재실행하려면 `--from-stage 08_camera`처럼 지정한다.
- `10_render`는 편집 가능한 BLEND 파일, 저해상도 MP4, Blender 검증 결과를 저장한다. `--compare`는 같은 인물·타이밍·카메라를 사용한 기존 실행기 대조군도 렌더링한다. 대조군은 기존 실행 계약을 수동 구성한 것으로, 기존 온라인 모델 응답과 프롬프트를 재현한 실험은 아니다.
- `05_action_selection`은 원문 요구 ID와 전체 연출을 보존하며 `06_motion`은 실행 가능한 트랙을 기록한다. `09_direction_validation`은 누락된 필수 요구, 실행할 수 없는 필수 프리뷰, 부족한 필수 행동 시간을 검출하고 해당 ID만 담은 재설계 요청을 만든다. 시간 기준은 프리비즈 검증용 추정치다.
- `11_delivery`에는 동일 확정 타임라인을 쓰는 MP4 지원·미지원 프롬프트와 에셋 역할, 대사 원문·화자·시간·보이스·동시 발화, 클립 경계 상태가 있다. 실행 상태는 완전 구현, 부분 구현, 미구현, 영상 모델 위임으로 관리한다. 이번 렌더에서는 실제 뿌리 좌표의 이동과 착석 접촉으로 걷기·앉기를 확인한다. 구현하기 어려운 부수 연출은 원래 목적과 시간을 두 프롬프트에 보존한다. 경계를 가로지르는 큐는 진단에 남긴다. 모델 호출과 영상 공급자 통합은 비교 검증 후 단계다.

## 구현 및 검증 범위

- 행동 원문과 ID를 보존하고, 명시된 공통 동작이 있을 때만 `blockingAction`을 실행한다. `level`은 선택한 표현 범위, `compiledLevel`은 트랙 생성 범위, `blockingVerified`는 렌더 관측 결과를 뜻한다. 미구현 연기는 Level 0, 상태나 방향은 Level 1, 위치나 자세 전환은 Level 2, 근접 Shot에서 강조하는 기본 접촉 및 몸짓은 Level 3으로 분류한다.
- `requirements[].blockingKind`에 `movement` 또는 `posture`를 명시하면 해당 필수 동작이 실행 가능한지 확인한다. 필수 이동의 좌표 변화가 없거나 시간이 부족하면 해당 행동 ID를 재설계 대상으로 기록한다. [50개 동작 분류](references/actions/module_review.md)에 모듈 재사용 범위를 정리했다.

- 행동 카탈로그에는 서기, 앉기, 눕기, 일어나기, 걷기, 달리기, 멈추기, 몸·고개 돌리기, 손 들기·내리기, 집기·들기·놓기, 바라보기가 있다. 공간 마크, 접근 거리, 지지면, 자세, 소유권과 실행 채널을 확인한다. 지원하지 않는 행동이 들어오면 원문 의도를 검토 결과에 남긴다. 표정과 미세 연출은 최종 영상용 성능 지시로 전달한다.
- `shape`, `upper_body`, `human`, `rigged` 프록시는 같은 동작 계산을 공유한다. 사진을 기준으로 수동 배치한 가구·벽·개구부와 검증용 프록시를 표시한다.
- 저장된 재설계 요청을 검토한 뒤 `--repair-patch`로 특정 행동만 교체할 수 있다. 패치 JSON은 `replacements`와 `additions` 배열을 가진다. 기존에 승인된 행동 ID와 공간 설정에 대한 변경은 거부한다.
- 보행 경로 검사는 평면 바닥과 직교 장애물 모델을 사용한다. 굽은 도로, 단차, 이미지에서의 자동 치수 추정은 후속 검증 범위다. 거실의 걷기·앉기·응시는 Blender에서 검증했다. 다른 행동은 동작별 렌더 검증이 더 필요하다.
- 모델 호출, 공급자 영상 제출 및 운영 전환 없이 재현하는 실험이다. 온라인 성공률, 모델 토큰 사용량, 최종 실사 품질은 이 실험으로 측정할 수 없다.

## 다중 공간 및 Shot

```powershell
$prototype = 'ai_video/video_higgsfield_jutsu/python_backend/previs/space_prototype'
python -m ai_video.video_higgsfield_jutsu.python_backend.previs.space_prototype.pipeline `
  "$prototype/examples/cross_cut.json" ai_video/runtime/space-prototype/cross-cut `
  --blender 'C:/Program Files/Blender Foundation/Blender 5.2/blender.exe'
```

- 입력의 `spaces`에는 장소별 고정 배치, 등장 인물, 필수 행동과 행동 타임라인을 담는다. 같은 장소의 재등장은 같은 ID와 로컬 좌표계를 참조한다. 인물이 다른 장소로 이동하면 `residence` 또는 `residences`로 체류 구간을 명시한다. 출발·도착 좌표는 각 장소의 좌표계로 기록한다.
- `cameras`는 장소별 카메라 설정, `shots`는 촬영 구간 및 대상, `edit`는 실제로 보여줄 Shot의 시간 및 편집 순서를 담는다. 초를 24fps 프레임으로 변환한다. 하드 컷, 같은 카메라 유지, 겹치는 구간의 디졸브, 두 화면 분할을 지원한다. 정확한 화면 밖 발화가 필요하면 Shot의 `visible`에 화면에 나오는 대상을 명시한다.
- `scenario.voiceCues`와 `scenario.audio`는 전체 시간에 배치한다. 음악, 효과, 환경음, 음성 파일을 지정하면 파일을 해당 구간으로 정렬해 합성한다. 대사 큐의 원문, 보이스, 감정, 동시 발화는 제출 자료에 남는다. 음성 합성이나 립싱크는 별도 구현이 필요하다.
- `02_review.json`에서 공간별 행동·동선 검증을 확인한다. `03_delivery.json`에 Shot 순서, 전환, 발화, 편집 경계 상태와 MP4 지원 여부별 프롬프트를 저장한다. `capture`에 Blender 파일과 Shot 마커가 저장되며, 완성된 프리비즈는 `previs.mp4`에 저장된다.
- `generationPolicy`는 시간 제한, 복수 장소와 복합 편집 지원 여부에 따라 통합·분할·혼합 후보 구간을 계산한다. 네이티브 대사 도중이나 디졸브 시작점의 분리를 피한다. 실제 공급자 제출에는 연결되어 있지 않다.
- 장소 간의 연속 이동 경로, 소지품 인계, 정밀 시점 카메라, 시간 경과에 따른 환경 변화 렌더링은 후속 범위다. 환경 변경 의도와 시점 촬영 요청은 제출 자료에 보존한다. 공간별 실행 데이터를 공유하는 교차 편집과 장소 간 연속 3D 동선은 서로 다른 범위다.

## 확정 공간에서 실제 설계와 제출

- `space.walkableAreas`는 장소 좌표계의 보행 가능 사각 영역이다. 이동의 `goal`은 `relation`, `targetId`, `viaAreaId`로 구성한다. `at`은 등록 지점, `near`는 가구에 등록된 접근점, `along`은 지정 영역 안에서 지점까지 이동하는 목표다. 종점과 경로, 행동 전후의 위치·자세·지지·소지는 `06_motion.json`에 기록한다.
- 단일 공간의 승인된 입력에 `pipeline --gemma --blender <경로>`를 사용하면 기존 모델 게이트웨이로 Gemma에 설계를 요청한다. 실패한 공간 목표를 다른 좌표로 대체하지 않는다. 이전에 승인된 동일 응답으로 카메라만 다시 검토할 경우 `01_gemma.json`의 `data.selection`을 사례의 `selections`로 저장하고 `--gemma` 없이 렌더링할 수 있다.
- 해당 결과는 24fps로 렌더링한다. `python -m ai_video.video_higgsfield_jutsu.python_backend.previs.space_prototype.live_submit <출력 폴더> --region singapore`는 필수 검증을 통과한 MP4만 기존 WAN 어댑터로 제출한다. 원격 프로젝트 기반의 콘솔 생성과 작업 기록은 분리돼 있으며 제출 결과는 출력 폴더의 `wan-submission.json`에 남는다.
