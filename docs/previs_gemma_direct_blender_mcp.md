# Gemma 직접 Blender 코드 생성과 Higgsfield MCP 프리비즈 연동

검토일 2026-12-10 · 로컬 서비스 기준 `dev-KH` / `e33dcf0` 및 당시 작업 파일

## 1. 적용 범위

프리비즈에서 **Blender 장면을 만드는 단계만** 선택적으로 교체한다. 현재 기본 경로는 유지한다.

| 경로 | 장면 구성 |
| --- | --- |
| A — 기존 기본 방식 | Gemma 장면 JSON → Python 정규화·보정 → 기존 컴파일러와 동작 라이브러리 → MCP 실행 |
| B — 실험 방식 | Gemma가 사용자 행동을 이해 → 독립 실행 가능한 Blender Python 작성 → 서버에서 코드 검사 → MCP 실행 → 실제 Blender 장면 검증 |

B의 장면 구성 코드는 `compile_scene()`, `build_declarative_scene()`, 기존 `scene_runtime.py`·`scene_motion.py`·`scene_interaction.py`·`scene_props.py`에 의존하지 않는다. Gemma가 Blender API로 객체 배치, 리그 포즈, 동작, 접촉, 키프레임, 카메라와 컷을 구현한다. MCP 호출, 검증, 아티팩트 회수에는 서비스의 기존 기능을 재사용한다.

```mermaid
flowchart TD
    I["입력 검사 · 캐릭터와 에셋 조회 · Job 및 세션"] --> M{"프리비즈 방식"}
    M -->|"A 기본"| A["Gemma 장면 JSON · 기존 Python 장면 구성"]
    M -->|"B 실험"| B["Gemma 직접 bpy 코드 · 제출 전 정적 검사"]
    A --> C["Higgsfield MCP 원격 Blender 실행"]
    B --> C
    C --> V["실제 장면 검증"]
    V --> R["프리비즈 MP4 렌더링 · 저장 · History"]
    R --> W["실행 계약 · 캐릭터와 음성 · 기존 WAN 제출"]
```

## 2. Higgsfield MCP 명세

아래 내용은 연결된 MCP 도구 스키마와 공식 3D Jutsu 실행 가이드를 기준으로 확인했다.

| 항목 | 요구사항 |
| --- | --- |
| 실행기 | Blender 5.2 헤드리스. 렌더 엔진은 `BLENDER_WORKBENCH`, `BLENDER_EEVEE`, `CYCLES` |
| 스크립트 | `scene_builder_3d_run_python`의 `code` 필드에 Python 소스 문자열 전달. 런타임에 `bpy`와 `artifacts` 사용 가능 |
| 구조화 결과 | 객체 이름, 프레임 범위 같은 간결한 JSON 직렬화 가능 값을 최상위 `result`에 할당 |
| 코드 크기 | 실제 제출 코드 전체의 UTF-8 바이트 수가 256 KiB 이하 |
| 시간 | 공식 가이드 기준 작업당 약 5분. 실행과 체크포인트·내보내기가 작업 기한에 포함됨. `waitSeconds`는 최초 응답 대기이며 최대 8초 |
| 상태 일치 | 프로젝트당 변경 작업 1개. `revision`과 `expectedSceneSequence`는 직전 조회 값 사용 |
| 네트워크와 파일 | 원격 Python에서 외부 URL이나 임의 파일을 가져오지 않음. 3D 모델은 `search_assets`와 `import_asset`의 카탈로그 경로 사용 |
| 디자인시트 | 현재 공식 가이드의 호스팅 경로는 사용자 파일을 3D 모델로 직접 가져오는 기능을 제공하지 않음. 디자인시트 이미지는 기존 캐릭터·WAN 외형 참조에 사용하고, Blender 장면에는 프록시나 지원되는 카탈로그 모델 사용 |
| 아티팩트 | `artifacts.file()`로 경로 할당 후 실제 파일을 쓰고 `publish()` 호출. 작업당 PNG·JPEG·MP4 최대 8개, 각 512 MiB 이하, 합계 1 GiB 이하 |

출처는 공식 MCP의 `get_preset_instructions`에서 확인한 `/3d-jutsu`, `/3d-jutsu/references/animation-audit` 및 `run_python`·`query_python`·`get_artifact` 도구 명세다. [Higgsfield 3D Jutsu](https://higgsfield.ai/3d-jutsu)

## 3. Gemma 출력과 코드 제출

Gemma 입력에 사용자 원문, 작업 길이·FPS·화면비, 등록 객체 ID, 이미 확인한 Blender 객체·리그 이름, 카메라 및 Blender API 제약을 포함한다. 출력은 바로 제출 가능한 Python 소스와 최소 검증 선언으로 구성할 수 있다. 최소 선언에는 객체 ID와 Blender 루트 이름, 행동·샷 구간, 주체·대상, 접촉·지지 기대 조건을 둔다. 기존 장면 JSON 스키마는 요구하지 않는다.

아래는 24fps로 움직임을 만드는 독립 코드의 일부다. 실제 장면 구성 스크립트에는 활성 카메라와 필요한 환경·인물·사물 생성까지 포함한다.

```python
import bpy

scene = bpy.context.scene
scene.frame_start = 1
scene.frame_end = 120
scene.render.fps = 24
scene.render.fps_base = 1.0

bpy.ops.mesh.primitive_cube_add(size=1.0, location=(-1.0, 0.0, 0.5))
actor = bpy.context.object
actor.name = "ACTOR_01"
actor.keyframe_insert(data_path="location", frame=1)
actor.location = (1.0, 0.0, 0.5)
actor.keyframe_insert(data_path="location", frame=120)
scene.frame_set(1)

result = {"actor": actor.name, "frames": [1, 120]}
```

서버는 제출 전에 문법, 허용된 Blender API와 실행 범위, UTF-8 바이트 수를 검사한다. 기존 `validate_generated_code()`는 문법과 일부 호출 규격을 확인하므로 재사용할 수 있다. 실행 격리와 파일·네트워크·프로세스·동적 실행 제한은 별도로 확인한다. 장면 구성과 파일 게시 권한은 서버에서 관리한다.

MCP 요청 형식은 다음과 같다. 숫자와 ID는 요청 형식을 보여주는 예시다.

```json
{
  "projectId": "<프로젝트 ID>",
  "operationId": "<이번 변경 작업 ID>",
  "revision": 1,
  "expectedSceneSequence": 3,
  "waitSeconds": 8,
  "code": "scene = bpy.context.scene\nresult = {'scene': scene.name}"
}
```

1. 새 프로젝트가 필요하면 `create_project`로 만들고, `get_project`로 최신 상태와 활성 작업을 확인한다.
2. `query_python`으로 버전·객체 이름·필요한 API를 확인한다. 해당 조회의 `revisionBefore`와 `sceneSequenceAfter`를 제출에 사용한다.
3. `run_python`을 제출한다. 진행 중이거나 연결이 끊기면 기존 ID로 `get_operation`을 조회한다.
4. `succeeded`일 때 확정된 `revisionAfter`를 사용한다. 리비전 충돌이면 장면을 다시 조회한 뒤 신규 ID로 변경안을 제출한다. 실행 시간 초과가 확정되면 같은 부하를 반복하는 대신 작업량을 줄이거나 변경을 분리한다.
5. Python 예외라면 오류 코드와 `stderrTail`을, 장면 불일치라면 실제 측정값과 기대 조건을 Gemma에 전달한다. 실험 기본안은 **최초 생성 1회 + 필요한 수정 최대 1회**다.

## 4. 실제 장면 검증과 MP4 출력

**코드 실행 성공과 사용자 요청 구현 성공을 따로 기록한다.** 서버가 관리하는 `query_python`으로 실제 장면을 측정한다. Gemma의 `result`는 객체 식별 등에 사용하고, 그 값만으로 실행 성공이나 공간 정확도를 확정하지 않는다.

- 시작, 행동 전환, 접촉·해제, 종료 프레임에서 객체 수량, 위치, 방향, 가시성, 지지면, 관통과 카메라 구도를 확인한다.
- 컵을 내려놓고 앉는 경우에는 컵이 지정 손에서 분리되어 테이블에 닿는 시점, 이후 컵 위치 유지, 착석 접촉과 순서를 확인한다.
- 주요 시점은 실제 활성 카메라에서 이미지로 확인하고, 구간 전체의 움직임은 MP4에서 확인한다. 관측이 없는 조건은 미검증으로 기록한다.

장면 확정과 MP4 렌더링을 별도 원격 작업으로 둔다. B의 비교에서는 장면 상태를 보정하는 기존 `render_previs()` 동작 대신, 아래와 같은 고정 렌더·게시 로직을 사용해 Gemma가 만든 배치와 애니메이션을 그대로 평가한다.

```python
import bpy

scene = bpy.context.scene
target = artifacts.file(name="previs.mp4", media_type="video/mp4")
settings = scene.render
settings.filepath = str(target.path)
settings.image_settings.media_type = "VIDEO"
settings.image_settings.file_format = "FFMPEG"
settings.ffmpeg.format = "MPEG4"
settings.ffmpeg.codec = "H264"

bpy.ops.render.render(animation=True)
target.publish()
```

완료 작업의 `generatedArtifacts`에서 ID를 얻어 `get_artifact`로 다운로드 정보를 받는다. 기존 MP4 저장 및 History 경로에 이어 붙인다. 처음에는 같은 카메라·FPS·프레임 범위와 낮은 출력 해상도로 A/B를 비교한다. 프리비즈 MP4는 Blender 애니메이션의 렌더 결과이며, WAN 생성은 기존 별도 단계다.

## 5. 기존 기능 연결 지점

| 코드 | 적용 범위 |
| --- | --- |
| [previs/routes.py](../ai_video/video_higgsfield_jutsu/python_backend/previs/routes.py#L97) | 기존 콘솔과 API 흐름에 실험 방식 선택값을 추가할 수 있음. 작업 메타데이터, 요청 지문과 재개 경로에도 방식 기록 |
| [previs/workflow.py](../ai_video/video_higgsfield_jutsu/python_backend/previs/workflow.py#L16) | `build_scene()`에서 A/B 분기. A의 기존 기본 동작 유지 |
| [previs/planning.py](../ai_video/video_higgsfield_jutsu/python_backend/previs/planning.py#L93) | 객체 등록, 디자인시트·캐릭터 매핑을 B에도 공급. 기존 전체 JSON 계획 생성은 A에서 사용 |
| [previs/compiler.py](../ai_video/video_higgsfield_jutsu/python_backend/previs/compiler.py#L174) | 기존 선언형 장면과 동작 번들 조립은 A에서 사용 |
| [code_validation.py](../ai_video/video_higgsfield_jutsu/python_backend/code_validation.py#L183) | 기존 생성 코드 정적 검사 재사용. B의 실행 제약은 제출 경계에서 확인 |
| [previs/execution.py](../ai_video/video_higgsfield_jutsu/python_backend/previs/execution.py#L121), [remote_tools.py](../ai_video/video_higgsfield_jutsu/python_backend/remote_tools.py#L272) | 프로젝트·리비전 조회, 작업 제출, 상태 대기, 오류 복구와 결과 수신 재사용 |
| [previs/rendering.py](../ai_video/video_higgsfield_jutsu/python_backend/previs/rendering.py#L209), [cloud_prelude.py](../ai_video/video_higgsfield_jutsu/python_backend/resources/cloud_prelude.py#L362) | 아티팩트 게시·회수와 MP4 저장 흐름 재사용. B는 렌더 단계에서 장면 보정을 적용하지 않음 |
| [scene_execution_audit.py](../ai_video/video_higgsfield_jutsu/python_backend/scene_execution_audit.py#L295), [previs_reference.py](../ai_video/video_higgsfield_jutsu/python_backend/previs_reference.py#L223) | B의 최소 선언과 서버 측정값을 기존 검증 입력 및 `executionContract`에 연결 |
| [audio_policy.py](../ai_video/video_higgsfield_jutsu/python_backend/audio_policy.py#L42), [video/preparation.py](../ai_video/video_higgsfield_jutsu/python_backend/video/preparation.py#L712) | 캐릭터·보이스, 지정 대사, 발화 시간·중첩, 최종 WAN 제출 재사용 |

현재 WAN 전달 계약은 객체·행동·샷 정보와 Blender 측정값을 결합한다. B의 MP4만 넘기면 이 계약이 구성되지 않는다. **최소 선언에서 확정한 객체 ID·시간과 서버가 얻은 실제 측정값**을 함께 넘긴다. 대사·언어·보이스·음향은 기존 계약에서 처리한다. 측정이 없는 항목에 생성 코드의 의도값을 넣어 관측값처럼 처리하지 않는다.

## 6. 적용 및 비교 검증 계획

1. B를 신규 실험 프리비즈 Job으로 연결해 기존 동작 코드 없이 원격 장면과 MP4가 완성되는지 확인한다.
2. 동일한 15초 원문·캐릭터·에셋·FPS·렌더 설정으로 A/B를 비교한다. 컵 두 개를 내려놓고 착석, 보고서 전달, 악수 후 나란히 걷기, 소파에서 일어서기, 운전석 탑승을 검증한다.
3. 최초 원격 실행 성공, 원문 대비 행동 정확도, 접촉·카메라 검증, 모델 코드 및 제출 코드 크기, AI 토큰·호출 수, 재실행 수, 전체 시간을 기록한다. A의 대체 결과는 B의 성공과 구분한다.
4. 저장된 B 결과에서 기존 WAN 제출문과 미디어를 재조합해 객체, 샷, 캐릭터, 발화 연결과 결과 저장을 확인한다. 실제 WAN 생성은 이 확인 이후 대표 사례에서 검증한다.

이번 문서는 코드와 MCP 명세를 검토해 정리한 것이다. B 경로 구현, 원격 코드 실행, 비교 렌더링 및 WAN 영상 생성 결과는 아직 검증하지 않았다.
