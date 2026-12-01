# 프리비즈 · Wan 독립 서비스

콘솔에서 숏폼 시나리오, 3D 프리비즈, Wan 영상을 생성하고 사용기록을 확인할 수 있습니다.
시나리오를 생성하면 제목과 프롬프트가 포함된 3~4개 씬이 채워집니다. 프리비즈 탭에서
길이와 화면 비율을 선택하고 요청을 보내면 프리비즈가 생성됩니다. 생성된 프리비즈나
업로드한 MP4와 에셋을 사용해 최종 영상을 만들 수 있습니다.

같은 세션의 후속 요청은 현재 장면 수정으로 처리합니다. 요청마다 v1, v2 순서로
사용자 지시, 분리된 장면·카메라 계획, 생성 코드와 상태를 서버 메모리의 작업 저장소에 기록합니다.
실패한 버전도 번호를 유지하며 다음 수정은 마지막으로 MP4와 코드가 저장된 성공 버전을 기준으로 합니다.
각 버전은 별도 원격 프로젝트에서 구성하여 앞선 버전의 장면을 보존합니다.
초기화 또는 명시적인 새 장면 생성은 새 장면의 v1로 시작합니다.
화면의 버전 기록에서 요청별 상태와 계획·코드를 확인할 수 있습니다.
완성된 결과와 사용기록은 디스크에 보관합니다. 작업·세션의 일반 상태는 메모리에서 관리하되,
단계별 원격 실행 체크포인트가 있는 작업은 서버 재시작 후에도 재개 API로 복구할 수 있습니다.

프리비즈 생성은 **선택 모델의 JSON 장면 설계 → Python 검증 → Python 장면 구성 → 렌더링**으로 처리합니다.
모델은 인물·사물의 고유 ID, 씬 순서, 행동 시간표, 카메라 구도와 시선 대상을 결정합니다.
Python은 좌표·키프레임·관절 연결, 실제 대상 경계를 이용한 카메라 거리 계산, 프로젝트 생성과 ID 유지,
원격 Blender 실행, MP4 저장·반환을 담당합니다. 모델이 반환한 Python 코드나 도구 호출은 실행하지 않습니다.

설계 JSON은 `scene_contract.py`, 실행 코드는 `scene_compiler.py`와 `resources/scene_runtime.py`,
원격 실행 순서는 `scene_pipeline.py`에서 관리합니다. 작업의 `sceneDesign`에 검증된 원본 JSON을,
`plan`에는 기존 영상 생성과 시나리오별 스냅샷에 호환되는 타임라인을 저장합니다.
후속 수정에서는 이전 설계와 요청을 같은 모델에 전달하고, 기존 버전을 보존하도록 새 버전용 프로젝트를 만듭니다.
동일 작업의 보정에는 기존 프로젝트를 재사용하며, 프로젝트 생성 여부가 불명확하면 목록을 확인하고 중복 생성을 중단합니다.

원격 Python 코드는 `remote_scene_program.py`에서 장면 데이터와 AST 의존성으로 필요한 정의만 선택합니다.
최종 UTF-8 코드가 요청당 256 KiB 이내이면 단일 실행을 유지합니다. 초과하면 압축으로 우회하지 않고
라이브러리·장면 데이터 준비와 객체 구성 → 동작 → 카메라 → 통합 검증으로 분할합니다.
모든 요청은 전송 전에 바이트 수를 검사하며, 같은 프로젝트의 revision/sceneSequence를 이어받습니다.
객체 참조·키프레임과 단계 컨텍스트는 Blender 객체 및 Text 데이터로 유지하고, 완료 단계를 반복하지 않습니다.
복구가 확인된 실패 단계만 최대 1회 재시도하며, 응답 유실은 기존 operationId 조회로 먼저 확인합니다.
통합 검증 결과가 없으면 렌더링을 시작하지 않습니다. 검증 경고는 기존 정책에 따라 기록하고 반환합니다.

`POST /api/jobs/{jobId}/resume`은 같은 jobId·sessionId·장면 버전으로 원격 단계를 재개합니다.
중복 실행 중이거나 완료된 작업은 409를 반환합니다. 체크포인트는
`ai_video/runtime/data/remote-executions/{jobId}.json`에 저장하며 전체 초기화 시 제거 대상입니다.
프로젝트 버전이 외부에서 변경됐거나 실패 단계의 안전한 복구를 확인할 수 없으면 편집을 반복하지 않습니다.

시나리오·프리비즈 경로는 최초 선택 모델을 유지합니다. API 장애 또는 JSON 오류로 GPT에 자동 전환하지 않습니다.
AI 전체 장면 설계는 기본 1회입니다. 형식·좌표·시간표 문제는 공통 어댑터와 Python 복구로 처리하며,
제한된 필수값 부분 보완을 제외하고 검증·분할 실행·재개를 이유로 전체 장면을 다시 설계하지 않습니다.
인증·요청량 제한·원격 Python 구현 오류는 임의의 모델 코드로 우회하지 않고 원인을 기록합니다.
입력 안전 검사는 유지하며, 별도 OpenAI moderation 서비스는 채팅 모델 전환에 해당하지 않습니다.
Gemma의 JSON 객체 출력에는 작업 지시와 출력 규격을 하나의 시스템 메시지로 전달합니다.
입력 검사에서 스키마 자체를 반환하는 등 형식이 잘못되면 같은 모델에 한 번 보정 요청하고,
계속 잘못되면 HTTP 503으로 중단합니다. 잘못된 검사 응답을 안전 판정으로 간주하지 않습니다.

현재 실행기는 사람·네발 동물·새의 프록시와 상자·구·원통 사물, 이동·걷기·달리기·손 흔들기·손 들기·
가리키기·뻗기·유지·손 휘두르기·회전·앉기·웅크리기·점프·넘어지기·눕기·비행의 블로킹을 제공합니다.
카메라는 고정·추적·궤도 이동·접근·팬과 와이드·전신·미디엄·클로즈 구도를 지원합니다.
정교한 표정·손가락·특정 사물의 기능과 최종 음성은 이 프록시 실행기의 재현 범위가 아니며,
원래 연출 의도는 장면 설명과 프롬프트에 유지해 최종 영상 모델에 전달합니다. 새로운 세부 동작은 Python 실행기에 추가해야 합니다.

제작 시작 시 기존 Higgsfield 워크플로 지침을 확인하며, 서버 로그는 `[previs-design]`,
`[previs-project]`, `[previs-scene]`, `[previs-finalize]`로 설계·실행·오류를 간소하게 기록합니다.
이전 자유 코드 생성 모듈은 저장된 코드 조회와 호환 검증을 위해 남겨두며 새 작업의 기본 경로에서는 사용하지 않습니다.

채팅 모델 기본값은 `gpt-6.1-terra`입니다. `PREVIS_DEFAULT_CHAT_MODEL`로 기본값을,
`PREVIS_CHAT_MODELS`에 쉼표로 구분한 모델 ID로 선택 목록을 설정할 수 있습니다.
모델 ID의 API 지원 여부와 계정 권한은 별도로 확인해야 합니다.

서버에서 `.env`를 준비하고 OPENAI_API_KEY, Alibaba API 키, 실제 공개 URL과
Higgsfield OAuth 콜백 설정을 확인하세요. 기존 서비스와 동일한 프로젝트명과
볼륨을 사용해야 이전 인증과 생성 결과에 접근할 수 있습니다.

```bash
docker compose config --quiet
bash deploy.sh 1.0.0 deploy
bash deploy.sh status
bash deploy.sh logs
curl http://127.0.0.1:9000/health
```

실제 공급사 인증과 영상 생성은 별도 확인이 필요합니다. /health는 프로세스 상태만 확인합니다.

### Docker 레지스트리

전체 서비스 이미지의 기본 저장소는 `registry.chatbaram.com/ai-pro-videocreate`입니다.
`IMAGE_REPOSITORY` 환경변수로 다른 저장소를 지정할 수 있습니다.

```bash
# 빌드 PC: 로그인 후 빌드 및 업로드
docker login registry.chatbaram.com
bash deploy.sh 1.0.2
bash deploy.sh push 1.0.2

# 운영 서버: 다운로드 후 기존 볼륨을 유지하여 실행
bash deploy.sh pull 1.0.2
bash deploy.sh reload 1.0.2
bash deploy.sh status
bash deploy.sh auth-status
```

이미지는 API·콘솔·인증 모듈·사용량 DB 연결·영상 처리 도구와 Playwright/Chromium을 포함합니다.
`.env`, `env.txt`, 인증 토큰·브라우저 프로필·생성 결과는 포함하지 않습니다.
운영 서버의 `.env`와 기존 `ai_video/runtime`, `previs-auth` 볼륨을 사용합니다.
컨테이너의 브라우저는 기본 headless이며, 초기 로그인은 준비된 영구 프로필이 필요합니다.
이전 로컬 이미지 이름으로 롤백할 때는 `IMAGE_REPOSITORY=ai-pro-videocreate bash deploy.sh reload <버전>`을 사용합니다.

### Windows 로컬 서버 재시작

프로젝트 루트에서 PowerShell을 열고 다음 명령을 실행합니다.

```powershell
.\restart-local.ps1
```

기존 로컬 서버를 종료하고 백그라운드로 다시 시작한 뒤 서버와 Higgsfield 연결 상태를 표시합니다.
재시작하면 진행 중인 작업이 중단될 수 있습니다. 스크립트 실행 정책으로 차단될 경우에는 다음 명령을 사용합니다.

```powershell
powershell -ExecutionPolicy Bypass -File .\restart-local.ps1
```

`restart-local.ps1`은 로컬 환경 전용 파일로 `.gitignore`에 포함되어 있어 Git에서 내려받지 않습니다.

### Higgsfield 브라우저 자동 승인

ID·PW를 읽어 입력하는 자동 로그인은 제거했습니다. `.env`의 `id`, `password`는 인증 코드에서 사용하지 않습니다.
기본 동작은 저장된 OAuth 토큰 복구·갱신이며, 재승인이 필요하면 콘솔의 연결 버튼으로 일반 브라우저에서 승인합니다.
서버가 Chromium을 자동으로 여는 기능은 기본 OFF입니다. 기존 로그인 세션으로 승인 화면만 자동 처리해야 하는 경우에만
`JUTSU_AUTH_BROWSER_AUTO_APPROVE=1`과 전용 프로필을 명시합니다. Google ID·PW 자동 입력은 지원하지 않습니다.

인증 기능은 `ai_video/jutsu_auth` 패키지에서 관리합니다. `manager.py`는 연결 점검·자동 복구·
브라우저 승인·준비 대기·종료를 담당하고, `router.py`는 기존 `/api/jutsu/*` API를 제공합니다.
내부 구현은 `storage.py`(OAuth SQLite), `oauth_flow.py`(승인·콜백),
`connection_state.py`(상태·전환 로그), `call_wait.py`(인증·응답 대기),
`client.py`(MCP 세션·도구 호출 큐)로 분리합니다. 기존 `jutsu_auth.py` import는 호환용으로 유지합니다.
메인 서비스는 관리자 초기화·시작·종료 및 라우터 등록만 수행합니다. 프리비즈와 영상 참조 준비는
공통 인증 준비 함수를 호출하며, 준비 대기는 `JUTSU_AUTH_READY_TIMEOUT_SECONDS`(기본 300초,
최대 600초)로 제한합니다. 인증 복구 때문에 이미 제출한 장면 변경 요청을 재전송하지 않습니다.
새 OAuth 흐름은 이전 흐름의 600초 재시도 제한 없이 브라우저 승인 대상이 됩니다.
OAuth SQLite와 브라우저 프로필의 기존 저장 위치는 유지됩니다.

콘솔의 프리비즈·영상 작업 카드에서 **AI 요청·반환 JSON**을 펼치면 사용자 요청사항,
호출별 실제 전송 JSON과 공급사 원본 반환 JSON을 확인할 수 있습니다. 호출 목록에서
설계·부분 보완·가이드 이미지·최종 영상 요청 등을 선택하며 실패 응답도 표시합니다.
프롬프트 본문은 자연어일 수 있고, 이를 포함한 API 요청과 반환은 JSON입니다.
시나리오 생성은 간단한 개요를 영상 연출로 확장하는 보조 기능입니다. 입력 검사와 구체화를 HTTP 1회로
통합하며, 기존 admission 계약과 로컬 입력 검사를 유지합니다. AI는 `admission`과 간소한 `scenario`만 반환합니다.
시나리오는 제목·개요·공통 연출과 씬별 `title/action/camera/sound/dialogue`로 구성합니다. 감정·최초 배치·상태 변화는
행동 문장에 통합하고, 공통 배경·연속성·음악은 별도 공통 연출 영역에 표시합니다. 대사가 없으면 표시하지 않습니다.
공통 연출에는 등장인물·배경·최초 상대 배치·영상 전체 유지 상태를 포함합니다. 씬은 이전 씬의 최종 자세·위치·상호작용에서
자연스럽게 이어지며, 카메라에는 대상·방향·구도·움직임 또는 고정/컷을 명시하도록 지시합니다. 제공된 에셋·사용자 지정 외형을
임의 설정으로 바꾸지 않으며, 촬영 연출에도 기존 콘텐츠 표현 제한을 우선 적용합니다. 이 지침은 기존 필드 안에서 처리합니다.
과거 객체 ID·에셋 연결·실행 수치·관계 그래프를 요구하던 프롬프트와 반환 규격은 시나리오 요청에서 제거했습니다.
원본 응답·정규화 기록·실제 HTTP 요청/응답과 횟수는 기존 세션 파일에 보존하며 별도 저장소를 추가하지 않습니다.
공통 연출은 AI가 생성해 결과 영역에 자동 표시하며 별도로 입력하지 않습니다. 사용자는 씬별 텍스트를 자유롭게 수정할 수 있습니다. 편집·저장 시 AI를 호출하지 않으며 최종 문장을
원본으로 전달합니다. 자유 편집 문장은 추측으로 재분류하지 않고 그대로 저장합니다. 새 시나리오는 프리비즈 의미
설계로 사전 변환하지 않습니다. AI 생성/직접 작성에 관계없이 실제 의미 해석과 실행 설계는 기존 프리비즈 단계가 담당합니다.
과거 세션의 유효한 설계 읽기 기능은 유지하며 충돌하는 설계는 재사용하지 않습니다.
시나리오 전용 지침은 `scenario/scenario_system.txt`, 간소한 JSON 규격·표시 변환은 `scenario/scenario_document.py`입니다.
시나리오 처리 모듈은 다음과 같이 분리되어 있습니다. 아래 경로는 `ai_video/video_higgsfield_jutsu/python_backend/` 기준입니다.

| 모듈 | 책임 |
| --- | --- |
| `api/scenario/router.py` | HTTP 요청 크기·JSON·상태 코드 처리 |
| `scenario/service.py` | 생성 슬롯, 사용량 수명 관리, 생성 결과 저장 및 조회·편집 흐름 |
| `scenario/shortform_scenario.py` | AI 1회 호출, 호출 기록·사용량 수집 |
| `scenario/prompt_builder.py`, `scenario/response_adapter.py` | 요청 구성, 반환 계약·admission 검사·공통 정규화 연결 |
| `scenario/scenario_document.py`, `scenario/session_workflow.py` | 씬 표시 변환, 세션 구성·편집 검증·기존 설계 무효화 |
| `scenario/repository.py` | 기존 세션 JSON의 원자적 파일 저장·조회 |
| `scenario/scenario_session.py`, `scenario/delivery.py` | 프리비즈 입력 문장·설계 재사용 판정, 최종 영상 연출 전달 |

기존 import와 세션 파일 형식은 유지합니다. 잘못된 편집 요청은 원본 세션을 변경하지 않으며, 편집·조회는 AI 호출 없이 처리합니다.

AI 설계 JSON은 공통 `ai_video/json_integrity.py`에서 사전 검사합니다. 배열 항목 안에 완전한 동일 필드 묶음과
서로 다른 ID가 반복된 경우에만 객체들을 분리 복원하며, 불완전하거나 충돌하는 중복 키는 덮어쓰지 않고 중단합니다.
HTTP 추적의 `rawResponseText`는 파싱 전 표현을 보안 마스킹하여 보존하며 중복 키도 유지합니다.
`previsDiagnostics.modelDataIntegrity`와 `semanticConversion.sourceNormalization`에서 중복·변경·미해결 참조와
객체·요구사항·상태 변경 수를 확인합니다. 미등록 에셋 참조만 제거하고 객체는 유지합니다.
중첩 요구사항과 상태 변경은 범위가 명확할 때 공통 위치로 이동합니다. 참조가 불명확하거나 필수 실행 값이 없으면
기존 공통 AI 부분 보완 예산 1회를 공유하며 전체 장면 재설계를 반복하지 않습니다.
Gemma 경로는 서버 호환성 확인 후 실제 `response_format: json_schema`를 전달하도록 설정했습니다.
실제 작업 재생 결과와 미해결 사항은 [무결성 복구 검증](docs/previs/ai-data-integrity-20261201.md)에 기록합니다.

프리비즈는 작업 이벤트, 영상은 작업 메타데이터에 저장하므로 이전 작업을 불러와서도 확인할 수 있습니다.
추가 AI 호출 없이 새로 실행하는 호출부터 기록하며, API 키·인증 헤더·서명 URL·이미지 바이너리는 표시하지 않습니다.

서버에 `JUTSU_AUTH_BROWSER_AUTO_APPROVE=1`과 `JUTSU_AUTH_BROWSER_PROFILE`을 지정하면, 저장된 인증 복구에 실패해 새 권한 승인이
필요할 때 서버가 전용 Chromium을 띄웁니다. 설정된 콜백과 앱을 확인한 뒤 승인 화면에서
**계속**을 누릅니다. 전용 프로필에 로그인 세션이 없다면 열린 브라우저에서 Higgsfield에
로그인해야 합니다. 이후 실행에서도 같은 프로필을 사용합니다.

Windows 로컬 콘솔에서 활성화하는 예시입니다.

```powershell
python -m pip install playwright
python -m playwright install chromium
$env:JUTSU_AUTH_BROWSER_AUTO_APPROVE = '1'
$env:JUTSU_AUTH_BROWSER_PROFILE = Join-Path (Get-Location).Path 'ai_video/runtime/data/jutsu-browser-profile'
.\start-local.ps1
```

서버에서 활성화하려면 서비스 실행 환경에 Playwright 및 Chromium을 설치하고, 서비스
사용자가 쓸 수 있는 전용 영구 프로필 경로를 지정합니다. 브라우저 창을 띄울 수 없는 환경은
로그인이 준비된 프로필과 `JUTSU_AUTH_BROWSER_HEADLESS=1`이 필요합니다.

## 데이터 저장과 전체 초기화

프리비즈 작업 조회 `GET /api/jobs/{jobId}`는 기본으로 완료 대기 모드입니다.
진행 중에는 최대 25초 동안 기다리고 미완료 시 본문 없는 `204`를 반환합니다.
클라이언트는 `204`를 JSON으로 파싱하지 않고 약 1초 후 재조회합니다.
완료 시 `state=completed`와 최종 `complete` 이벤트·전체 토큰 사용량을 반환하며,
실패 시 `state=failed`와 오류를 반환합니다. 내부 진행 로그와 도구 응답은 서버에 유지합니다.
기존 진행 조회가 필요한 진단용 클라이언트는 `?completeOnly=false`를 명시합니다.
콘솔과 API 클라이언트 스크립트를 백엔드와 함께 반영해야 합니다.

완성된 프리비즈·생성 영상·업로드 원본은 영구 보관합니다. 새 파일과 영상 작업의
`expiresAt`은 `null`이며 자동 정리는 완성된 파일을 삭제하지 않습니다.
오래된 미완료 `.part` 파일의 정리는 별도로 유지합니다.

기존 자료 전환 API `POST /api/usage-history/retention/permanent`는 유지하며,
콘솔 History의 일회성 전환 버튼과 호출 스크립트는 제거했습니다.
API는 페이지·숨김 여부와 무관하게 저장소 전체의 남아 있는 파일 인덱스와 완료 영상
작업의 만료값을 영구 보관으로 전환합니다. 반복 실행해도 안전하며 생성·삭제 요청은 하지 않습니다.
파일이 남아 있다면 만료된 자료도 다시 조회할 수 있고, 이미 삭제된 파일은 복원하지 않습니다.
SQLite 운영 저장소와 로컬 JSON 저장소가 같은 API를 지원합니다.

생성 관련 영구 데이터는 `ai_video/runtime` 아래에 저장합니다. Docker에서는 같은 구조를
`/app/ai_video/runtime`에 서버 프로젝트의 `./ai_video/runtime`을 직접 연결합니다.
운영 프로젝트가 `/home/chat_bot/AI_Pro_VideoCreate`라면 실제 저장 위치는
`/home/chat_bot/AI_Pro_VideoCreate/ai_video/runtime`입니다.
콘솔 History도 동일한 연결을 통해 `archive/usage-history.sqlite3`에서 기록을 읽고,
`archive`, `recovered`, `wan`의 영상과 `data`의 작업 정보를 조회합니다.

| 하위 폴더 | 저장 내용 | 서버 폴더 |
| --- | --- | --- |
| `data` | 영상 작업·캐릭터 등록 DB `wan-jobs.sqlite3`, 파일 등록 DB `media-archive.sqlite3`, 에셋–객체 연결 DB `asset-object-bindings.sqlite3`, 업로드 에셋 `wan-assets/` | `ai_video/runtime/data` |
| `archive` | 프리비즈 보관 파일과 콘솔 History DB `usage-history.sqlite3` | `ai_video/runtime/archive` |
| `recovered` | 복구된 프리비즈 결과와 메타데이터 | `ai_video/runtime/recovered` |
| `wan` | 최종 영상, 씬 스냅샷, 가이드 이미지 | `ai_video/runtime/wan` |
| `wan-inputs` | 업로드한 프리비즈 MP4와 메타데이터 | `ai_video/runtime/wan-inputs` |

로컬에서 작업 내역, History, 생성 결과를 전부 초기화하려면 서버를 중지한 뒤 위 다섯 하위 폴더를
삭제합니다. 재시작하거나 새 생성 작업을 수행하면 필요한 폴더가 다시 만들어집니다.
Docker에서도 서비스 중지 후 서버의 위 다섯 폴더를 초기화합니다. 인증 유지가 필요하면
`previs-auth` 볼륨과 로컬의 `ai_video/jutsu_auth/data`를 보존합니다.

이전 컨테이너의 `/app/ai_video/video_higgsfield_jutsu/data`에 남은 작업 데이터를 보존하려면
컨테이너를 교체하기 전에 백업해 `ai_video/runtime/data`로 옮깁니다.
기존 Docker 볼륨을 사용하던 운영 서버는 서비스를 중지하고 다섯 볼륨의 내용을
위 표의 대응 폴더로 복사·대조한 뒤 새 Compose 설정으로 컨테이너를 재생성해야 합니다.
MP4뿐 아니라 DB와 JSON 메타데이터도 함께 복사해야 기존 History를 유지할 수 있습니다.
이관 확인 전에는 기존 볼륨을 삭제하지 않습니다.
`deploy.sh`는 배포 전에 마운트된 폴더의 소유자를 서비스 사용자로 설정합니다.
[배포 및 로그 명령어](배포_및_로그_명령어.md)

라우터는 기능별 `router.py`에서 관리합니다. [라우터 구성 안내](docs/architecture/router-structure-20261130.md)를 참고하세요.

백엔드는 기능별 패키지로 관리합니다. [백엔드 구조와 파일 이동표](docs/architecture/backend-structure-20261130.md)를 참고하세요.

- `python_backend/app.py`: 앱 조립 및 기존 공개 진입점.
- `python_backend/api/`: 시나리오·프리비즈·영상 API와 서비스 수명 관리.
- `python_backend/previs/`: 설계·동작·카메라·원격 실행·검증·Blender 리소스.
- `python_backend/video/`: 영상 준비·프롬프트·모델별 연동·검증.
- `python_backend/assets/`, `contracts/`, `safety/`, `storage/`, `usage/`, `shared/`: 기능별 공통 관리.
- `python_backend/video/providers/wan.py`: Wan 전용 API 연동. 공통 처리와 분리합니다.

기존 API 주소와 SQLite 테이블, runtime·인증 데이터 경로를 유지합니다. 테스트는 루트 `tests/`의 기능별 폴더에서 실행합니다. 구조 이동을 서버에 반영할 때는 새 패키지와 리소스를 모두 포함해 이미지를 재빌드해야 합니다.

자동 수정 흐름: 사전 검증 → AI 수정 → 필요 시 부분 재구성·보완 → 재검증 → 씬 구성·렌더링 → MP4 조회.
확정된 원격 Python 예외·실행시간 초과도 오류·stderr·현재 코드와 함께 AI에 전달합니다.
변경 코드에는 새 operationId를 사용하며, 같은 실패 operationId의 재실행을 차단합니다.
통신 결과가 불확실하거나 인증이 실패한 경우에는 장면 변경을 무작정 재전송하지 않습니다.
전체 메인 처리 단계는 24회로 제한하며, 완료되지 않은 작업을 성공 처리하지 않습니다.
수정 이력은 작업의 repairHistory에 보관합니다. 인사처럼 일부 관절만 필요한 동작은 AI가
previs_register_motion(..., required_markers=['R_Hand'])처럼 실제 요청에 필요한 관절을 지정합니다.
동작을 채우는 코드는 AI가 작성하며 검증기가 임의의 안무를 삽입하지 않습니다.


## 공간 가이드와 동작 가이드

콘솔과 업로드 화면에서 **첫 씬 기준 · 후속 씬 연속 연결 (테스트)** 방식을 선택할 수 있습니다.
실제 비교 시험이 첫 기준 이미지 검증에서 중단되어 기본값은 기존 시작·종료 이미지 방식으로 유지합니다.
API의 `referenceMode=text_continuity`는 첫 이미지를 시작 상태의 기준으로 사용하고,
후속 이미지·타임라인은 행동·대사·사건·구도 의도를 참고합니다. 다음 씬의 절대 위치나 자세로
초기화하지 않고 직전 위치·속도·접촉 상태와 카메라 흐름에서 이어갑니다.
명시적인 컷·장소 변경·시간 점프와 필수 사건 시점은 유지합니다.
이미지는 모두 참조 이미지로 보내며 종료 이미지를 강제 종료 프레임으로 전달하지 않습니다.
첫 가이드의 검증에 실패하면 후속 가이드로 대체하지 않고 해당 생성 준비를 중단합니다.
기존 `text_endpoints`와 API의 `auto` 기본 동작, 이미 저장된 요청의 재시도 설정은 유지합니다.

Wan 생성의 기본값은 `referenceMode=spatial`입니다. 프리비즈의 소수 프레임과 시간 흐름을 분석하고, AI가 주요 씬을 선택하여 등록 에셋으로 다시 그린 공간 가이드를 검증하고 참조 이미지로 전달합니다. 기본 방식에서 MP4는 Wan에 전달하지 않습니다. `spatial_motion`을 선택하면 공간 이미지와 원본 동작 MP4를 함께 전달합니다. 기존 `video`(MP4+에셋), `images`(에셋+텍스트) 방식도 유지합니다.

`spatialInput`은 `references`, `first_frame`, `first_last`입니다. 시작/종료 이미지는 다른 참조 이미지·영상과 혼합하지 않습니다. 참조 이미지 방식에서는 에셋과 공간 이미지 합계가 공급사 한도인 10장 이하여야 합니다. `spatialGuideCount`의 기본값은 `auto`입니다. 원본 에셋과 가이드 합계 10장 안에서 AI가 필요한 주요 씬을 선택합니다(에셋 3장 → 가이드 최대 7장). 숫자 1~9를 지정하면 생성 수의 상한으로 사용합니다. 비슷한 구도로 남은 자리를 채우지 않습니다. 시작 이미지는 1장, 시작·종료는 2장입니다.

생성한 Blender 장면은 객체 ID·계층·대상 루트와 카메라의 프레임별 좌표를 JSON 아티팩트로 내보냅니다. 해당 정보가 없거나 업로드 MP4만 있으면 명시적으로 2D 영상 분석을 사용합니다. 이는 관절 추적/정확한 3D 복원을 보장하지 않습니다.

공간 가이드 생성에는 `OPENAI_API_KEY`가 필요합니다. 이미지 모델은 `SPATIAL_GUIDE_IMAGE_MODEL`(기본 `gpt-image-2`), 분석 모델은 `VIDEO_PROMPT_MODEL` 또는 기본 채팅 모델을 사용합니다. 이미지 생성·분석 요금이 영상 생성 요금에 추가됩니다. 가이드 검증 실패 시 발견한 문제를 이미지 모델에 전달해 한 번 수정합니다(이미지당 최대 2회 생성). 응답 유실로 접수 여부를 알 수 없는 이미지 요청은 재전송하지 않습니다. 수정 후에도 구도·에셋 검증에 실패하면 Wan 유료 호출 전에 중단하며 원본 프리비즈로 자동 대체하지 않습니다.

프롬프트만으로 이미지 모델의 구도·크기 보존을 보장할 수 없습니다. 실제 매/토끼 예제에서 외형 교체는 되었으나 위치·크기가 변하여 검증이 거절했습니다. 이 구조의 영상 품질 향상은 동일 장면의 A/B 생성으로 별도 평가해야 합니다. 가이드 이미지와 진행 상태는 작업 카드 및 `/api/wan/jobs/{id}`에서 확인합니다. 미리보기는 `/api/wan/jobs/{id}/guides/{index}`입니다. 파생 가이드 파일에도 5일 보관 정책을 적용합니다.


### AI 주요 씬 선정

새 요청은 `spatialGuideSelection=key_scenes_v1`을 저장합니다. 씬/장소 전환, 카메라 구도·샷 크기 변화, 캐릭터 첫 등장·재등장, 상대 배치 변화, 최종 구도를 기준으로 AI가 선택합니다. 기본 공간 참조 이미지 모드에서는 시작·최종 구도를 우선 확보하고 추가 씬을 중요도순으로 배정합니다. 한 자리만 남으면 최종 구도를 선택합니다. 기존 접수 작업의 선택 정책과 요청 ID는 유지합니다.

영상 전체를 시간 간격과 시각 변화로 조사하고 최대 64개의 저해상도 후보 이미지를 AI에 보여줍니다. 긴 영상도 받지만, 유한한 후보 분석이라 아주 짧은 이벤트의 완전한 검출은 보장하지 않습니다. 선택한 실제 프레임 번호·시각·사유는 가이드 manifest와 작업 metadata에 저장하여 재개 시 동일하게 사용합니다. AI 분석 실패를 균등 간격 선택으로 몰래 대체하지 않습니다. 로그 `[spatial-scenes]` 및 작업 카드에서 선정 사유와 예산 내 선택 수를 확인할 수 있습니다. 이미지 수가 늘면 생성 비용과 대기 시간이 늘어납니다.

시나리오 탭의 Response 아래 **시나리오 저장 내용·호출 기록**을 펼치면 서버에 저장된 표시용 본문과 후속 생성용 `scenarioProduction` JSON을 조회할 수 있습니다. `저장된 내용 조회`는 읽기 전용이며 AI 호출이 발생하지 않습니다. 카드 편집은 영상 생성하기로 저장되기 전까지 조회에 반영되지 않습니다. 기존 시나리오에 내부 설계가 없으면 그 상태를 표시합니다. 시나리오 실제 AI 전송 기록은 Response의 `aiExchanges`, 횟수는 조회 영역의 `실제 API N회` 및 `callAudit`에서 확인합니다. 프리비즈·영상 호출은 해당 탭의 AI 요청·반환 JSON에서 확인합니다.


개발 문서는 [개발 문서 목록](docs/README.md)에서 기능별로 확인할 수 있습니다.
