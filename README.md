# AI Pro VideoCreate

AI Pro VideoCreate는 숏폼 시나리오, Higgsfield 3D 프리비즈, 여러 모델을 이용한 최종 영상 생성, 영화 프로젝트 편집을 제공하는 FastAPI 서비스입니다.

## 프리비즈 처리

| `previsMode` | 처리 방식 |
| --- | --- |
| `gemma_json` | 모델의 JSON 설계를 Python에서 검증·보완하고 Blender 실행 코드로 컴파일합니다. |
| `declarative` | 기존 JSON 방식. 요청에서 모드를 생략하면 API는 이 방식을 사용합니다. 초기 설계와 조건부 보정 단계에 별도 모델 설정을 사용할 수 있습니다. |
| `direct_blender` | 모델이 Blender Python 코드를 작성합니다. 서버가 문법·허용 모듈·실행 형식을 검사한 후 Higgsfield에서 실행합니다. |

JSON 경로의 모델은 인물·사물 ID, 행동과 시간 범위, 관계, 카메라 구도를 설계합니다. Python은 객체 참조와 씬 연속성, 시간 범위, 위치·자세와 접촉 등 실행에 필요한 데이터를 검증하고 Blender 실행 코드를 구성합니다. 적용 가능한 결정적 보정과 조건부 의미 보정을 거쳐 다시 검증합니다. 렌더링 후 확인된 장면 실행 정보는 최종 영상의 카메라와 동선 참조에 사용됩니다.

프리비즈는 동작과 공간 관계를 확인하는 블로킹 영상입니다. 최종 캐릭터 외형, 의상, 질감, 발화와 소리는 영상 모델의 제출 데이터에서 따로 지정합니다. 필수 동작이나 물리 관계를 모두 확인하지 못한 경우에도 검토용 MP4가 저장될 수 있습니다. 이때 `completionStatus`와 `requestCompliance`로 완성 여부를 구분합니다.

Higgsfield 연결이 끊기면 저장된 프로젝트 ID와 원격 작업 ID로 상태를 확인합니다. 접수 여부가 불확실한 요청은 작업을 다시 실행하기 전에 기존 원격 상태를 조회합니다.

## 최종 영상 모델

| 공급사 ID | 모델 | 인증 환경변수 |
| --- | --- | --- |
| `wan` | Wan 3.0 (`wan3.0-video`) | `DASHSCOPE_API_KEY` 또는 `ALIBABA_API_KEY` |
| `replicate_video` | HappyWan (`alibaba/happywan`), Hailuo 03 (`minimax/h3`), Seedance 2.x 계열 | `REPLICATE_API_TOKEN` |
| `meta_video` | Muse Video 2 (`muse-video-2.0`) | `META_MODEL_API_KEY` 또는 `MODEL_API_KEY` |

별도 설정이 없으면 HappyWan을 우선 선택합니다. 선택한 모델을 사용하기 어렵고 요청 조건이 맞으면 설정된 Wan으로 대체할 수 있습니다. 기본 공급사는 `VIDEO_DEFAULT_PROVIDER`로 지정할 수 있습니다. `GET /api/video/config`에서 현재 모델 목록, 인증 설정 여부, 입력 방식과 각 모델의 한도를 확인합니다. 모델 목록에 표시되더라도 최종 요청에 사용된 모델은 작업의 `videoModelSelection`에서 확인할 수 있습니다.

각 모델은 동일한 장면 실행 정보와 에셋을 참고하되, 모델별 어댑터가 프롬프트와 첨부 미디어를 지원 형식에 맞춰 조립합니다. 프롬프트 길이, 영상 길이, 해상도, 참조 이미지와 음원 개수는 모델마다 다릅니다. Seedance 전용 조립 모듈은 [seedance_assembly.py](ai_video/video_higgsfield_jutsu/python_backend/video/seedance_assembly.py)에 있습니다.

### 참조 입력과 오디오

- **MP4+에셋 (`video`)**은 MP4를 카메라·배치·동선 참고에, 연결 에셋을 인물 외형·의상·배경 참고에 사용합니다.
- **공간 가이드 (`spatial`)**는 검증된 공간 이미지를 사용합니다. **공간+동작 (`spatial_motion`)**은 모델이 지원하는 경우 공간 이미지와 동작 MP4를 함께 사용합니다.
- **이미지 (`images`)**와 **텍스트 (`text`)**는 선택한 모델에서 제공되는 경우 사용할 수 있습니다. 공간 가이드의 `spatialInput` 및 `spatialGuideCount`는 모델과 시작·종료 프레임 설정에 따라 적용됩니다. `auto`는 가이드 선택을 서버에 맡깁니다.
- 공간 가이드 검증은 필수 불일치와 측정 불확실성을 구분합니다. 필수 불일치는 생성 준비를 막을 수 있고, 일부 측정 경고는 기록 후 진행됩니다.
- HappyWan의 **실사화 지시**는 기본 OFF입니다. ON일 때 실사풍 지시를 추가합니다. 연결된 캐릭터 시트에서 얼굴 패널을 확보할 수 있으면 해당 패널을 참조로 전달합니다.
- 지원 경로에서 **Voice**는 기본 ON, **Music**은 기본 OFF입니다. 기본 사운드 정책은 장면의 환경음을 허용하고, 지정된 발화는 원문·화자·시간을 기준으로 전달합니다. Music 사용에는 첨부 음원이 필요합니다. 음악으로 립싱크를 구동하는 작업은 Voice를 끄고 Music을 켭니다.

## 주요 API

| 요청 | 용도 |
| --- | --- |
| `POST /api/shortform/scenario` | 숏폼 시나리오 생성 |
| `POST /api/shortform/scenario/directions` | 시나리오 연출 정보 생성 |
| `POST /api/previs/generate` | 프리비즈 요청 접수 |
| `GET /api/jobs/{job_id}` | 프리비즈 상태·결과 조회 |
| `GET /api/jobs/{job_id}/media/{index}` | 프리비즈 미디어 조회 |
| `GET /api/video/config` | 영상 모델 및 기능 조회 |
| `POST /api/video/assets` | 참조 에셋 등록 |
| `POST /api/video/generate` | 최종 영상 요청 접수 |
| `GET /api/video/jobs/{job_id}` | 영상 작업 조회 |
| `GET /api/video/jobs/{job_id}/video` | 최종 MP4 조회 또는 다운로드 |
| `GET /api/video/jobs/{job_id}/guides/{index}` | 공간 가이드 조회 |
| `GET /api/console/workload` | 서버 작업 수와 대기열 한도 조회 |
| `GET /api/usage-history` | 생성 이력 조회 |
| `/api/movies/*` | 영화 프로젝트, 계획·스토리보드, 이력, 내보내기 |
| `GET /api/jutsu/status` | Higgsfield 연결 상태 조회 |

기존 `/api/wan/*` 경로는 `/api/video/*`의 호환 경로입니다. 영상 모델은 경로 이름과 별도로 요청과 서버 설정에서 결정합니다.

프리비즈 상태 조회는 기본으로 최대 25초 대기합니다. 미완료 응답은 본문 없는 `204`이며 `Retry-After: 1`을 반환합니다. 중간 이벤트가 필요하면 `?completeOnly=false`를 사용합니다. 기본 서버 실행 동시 작업 수는 10개이며 `CONSOLE_MAX_CONCURRENT_JOBS`로 설정합니다. 영상 생성 대기열 한도는 10개입니다.

## 실행과 배포

프로젝트 루트의 `.env`에 사용하는 채팅·이미지·영상 공급사 설정을 넣습니다. 서버의 기본 채팅 모델은 `gemma4-26b-a4b-it`이며 `PREVIS_DEFAULT_CHAT_MODEL`과 `PREVIS_CHAT_MODELS`로 기본값과 추가 선택 목록을 설정할 수 있습니다. 영상 입력 분석 모델은 `VIDEO_PROMPT_MODEL`, 기존 JSON 프리비즈의 보정 모델은 `PREVIS_REPAIR_MODEL`에서 설정할 수 있습니다.

OpenAI 호출은 허용된 `db_name`에 대해 DB의 `api_account_server`로 계정을 선택합니다. 값 1은 `OPENAI_API_KEY`, 2는 `OPENAI_SECOND_API_KEY`, 3 또는 비어 있거나 매칭되지 않는 값은 `OPENAI_ASADAL_API_KEY`를 사용합니다. 계정 선택 로그에서 키는 환경변수명으로만 표시합니다.

### 로컬 실행

Python 의존성을 설치하고 FFmpeg와 FFprobe를 PATH에서 사용할 수 있게 준비합니다.

```powershell
python -m pip install -r requirements.txt
python -m uvicorn service_app:create_app --factory --host 127.0.0.1 --port 9000
```

로컬 환경에 `restart-local.ps1`이 있는 경우 이 스크립트로 기존 서버를 재시작할 수 있습니다. 로컬 전용 스크립트와 `local_support/`는 Git에서 제외합니다.

### Docker 배포

```bash
docker compose config --quiet
docker compose up -d --build
curl http://127.0.0.1:9000/health
```

`/health`는 프로세스 상태를 반환합니다. Higgsfield 연결은 `/api/jutsu/status`, 모델 설정은 `/api/video/config`에서 별도로 확인합니다.

운영 이미지의 기본 레지스트리는 `registry.chatbaram.com/ai-pro-videocreate`이며 `IMAGE_REPOSITORY`로 변경할 수 있습니다.

```bash
# 빌드 PC
docker login registry.chatbaram.com
bash deploy.sh 1.0.2
bash deploy.sh push 1.0.2

# 운영 서버
bash deploy.sh pull 1.0.2
bash deploy.sh reload 1.0.2
bash deploy.sh status
bash deploy.sh auth-status
```

개발 이미지는 `registry.chatbaram.com/ai-pro-videocreate-dev:dev`로 빌드하고 푸시합니다. 개발용 저장소는 `DEV_IMAGE_REPOSITORY`로 변경할 수 있습니다.

```bash
bash deploy.sh dev
bash deploy.sh push dev
```

이미지는 API, FFmpeg, Playwright/Chromium을 포함합니다. 운영 설정과 생성 파일은 서버의 `.env`와 영구 마운트에서 읽습니다. 배포 명령과 로그 조회는 [배포 및 로그 명령어](배포_및_로그_명령어.md)를 참고합니다.

### 운영 콘솔 로그인

운영 서버의 환경 파일에 `PREVIS_PRODUCTION_CONSOLE_USERNAME`, `PREVIS_PRODUCTION_CONSOLE_PASSWORD`(UTF-8 16~256바이트), `PREVIS_PRODUCTION_CONSOLE_ASSET_DB`를 설정한 뒤 `PREVIS_PRODUCTION_CONSOLE_LOGIN=1`로 켭니다. 에셋 콘솔이 기존 `php8.han.kr`의 개발 에셋을 사용해야 하면 DB를 `dev_user`로 지정합니다. 로그인 주소는 `https://api-aipro.chatbaram.com/v1/previs/console/login`입니다. HTTPS 프록시는 공개 Host를 백엔드에 전달해야 합니다. 현재 단일 Uvicorn 워커에서 세션을 관리하며 컨테이너를 재시작하면 다시 로그인해야 합니다.

`php8.han.kr/study/`에서 제공하던 에셋·숏폼 페이지는 기능을 켤 때 같은 파일명의 `https://api-aipro.chatbaram.com/v1/previs/` 페이지로 리다이렉트합니다. 숏폼과 영화의 쿼리 문자열은 리다이렉트 시 보존합니다. 로그인은 콘솔 화면, 생성·조회 요청 및 호환 경로에도 적용됩니다. 상태 확인, History 전송, Higgsfield OAuth 콜백은 기존 방식으로 동작합니다. 브라우저 세션 없이 공유 API를 호출하는 클라이언트는 운영 전환 전에 확인해야 합니다.

### Higgsfield 인증

저장된 OAuth 토큰을 재사용하거나 갱신합니다. OAuth 콜백은 `JUTSU_OAUTH_REDIRECT_URL`과 배포 주소가 일치해야 합니다. 프리비즈의 인증 준비 대기는 `JUTSU_AUTH_READY_TIMEOUT_SECONDS`로 설정하며 기본 300초, 최대 600초입니다.

기존 로그인 세션으로 승인 화면을 처리하려면 `JUTSU_AUTH_BROWSER_AUTO_APPROVE=1`과 전용 `JUTSU_AUTH_BROWSER_PROFILE`을 설정합니다. 자동 승인은 기본 OFF이며 Google 아이디·비밀번호 입력은 지원하지 않습니다. Docker에서 headless 승인을 사용하려면 미리 로그인된 전용 프로필이 필요합니다.

## 저장과 보관

기본 서버 모드는 프리비즈 작업에 메모리 저장소, 영상 작업과 사용기록에 SQLite를 사용합니다. 신규 완료 프리비즈, 영상, 업로드 원본은 영구 보관합니다. 저장된 항목은 이력 삭제 API로 정리할 수 있습니다. 예전 만료값을 일괄 제거하는 `POST /api/usage-history/retention/permanent`는 호환용으로 유지하며 파일이 이미 삭제된 자료는 복원하지 않습니다.

| `ai_video/runtime/` 아래 경로 | 내용 |
| --- | --- |
| `data/` | 영상 작업 DB `wan-jobs.sqlite3`, 파일 인덱스 `media-archive.sqlite3`, 에셋 등록 파일과 연결 DB, 시나리오 세션, 사용량 전송 대기 및 이력 삭제 DB |
| `archive/` | 완료된 프리비즈와 메타데이터, 생성 이력 DB `usage-history.sqlite3` |
| `recovered/` | 복구된 프리비즈 결과와 메타데이터 |
| `video/<job_id>/` | 최종 `result.mp4`, 공간 가이드, 작업 파일과 GIF 내보내기 |
| `wan/<job_id>/` | 이전 작업의 `wan.mp4` 및 관련 파일을 읽는 호환 경로 |
| `wan-inputs/` | 업로드한 프리비즈 MP4 및 메타데이터 |
| `movie/` | 영화 프로젝트와 리비전, 작업 이력, 스토리보드와 내보낸 MP4 |

Compose는 호스트의 `./ai_video/runtime`을 `/app/ai_video/runtime`에 연결하고, `previs-auth` 볼륨을 `/app/ai_video/jutsu_auth/data`에 연결합니다. 재배포나 이전 시 기존 런타임 폴더와 인증 볼륨을 함께 보존합니다. 이전 환경의 생성 결과를 옮길 때는 MP4와 연결 DB·JSON을 함께 백업합니다.

운영용 `deploy.compose.yaml`은 호스트의 `VIDEO_LOG_IMAGE_HOST_ROOT`를 컨테이너의 `/FileUpload`에 연결합니다. 운영 공개 파일은 테넌트의 업로드 도메인과 chatbotid 하위에 저장합니다. 공간 가이드는 `guide-images/`, 최종 영상은 `previs-video/`를 사용합니다. 쓰기 권한이 필요하며, 영상 공개 저장에 실패하면 기존 작업 영상 조회 경로를 사용합니다. 로컬 기본 Compose에는 이 마운트가 없습니다.

### 운영 완료본을 개발 PC History에 보관하기

운영에서 생성하고 개발 PC에 영구 보관하려면 운영·로컬 양쪽에 동일한 전용
`PREVIS_HANDOFF_TOKEN`(32자 이상)을 비공개 환경 설정으로 지정합니다. 로컬 PC의
`.env`에 `PREVIS_HANDOFF_SOURCE=https://api-aipro.chatbaram.com/v1/previs`를 설정하고
`restart-local.ps1`로 콘솔을 실행합니다. 콘솔 백엔드가 실행되는 동안 2분마다
운영을 확인하고, 인증된 연결로 MP4와 작업 메타데이터를 수신합니다. 토큰은
브라우저에 제공되지 않습니다. 운영의 비밀값은 저장소에 커밋하지 않습니다.

운영 배포는 기본적으로 로컬 History 전송을 사용합니다. 운영 환경에 토큰을
설정하고 `bash deploy.sh reload <이미지 버전>`으로 적용합니다. 토큰이
없으면 배포 스크립트가 기존 서비스를 교체하기 전에 중단합니다.
직접 빌드하는 경우 서버에 최신 `deploy.sh`, `compose.yaml`, `deploy.compose.yaml`을
반영하고 `bash deploy.sh <이미지 버전> deploy`로 컨테이너를 교체합니다.
이미지 빌드나 기존 컨테이너 재시작만으로는 마운트가 바뀌지 않습니다.
스크립트는 교체 전 검사 컨테이너와 교체 후 실제 서비스에서 저장 경로를 확인합니다.
운영 중에는 `bash deploy.sh storage-status`로 같은 검사를 실행할 수 있습니다.
기존 컨테이너에 어느 Compose 파일로 배포했는지 확인하려면 다음 명령을 사용합니다.

```bash
docker inspect ai_pro_videocreate-video-1 \
  --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}'
```

운영의 기존 `ai_video/runtime`은 읽기 전용입니다. 콘솔 History용 프리비즈·최종
MP4와 작업 메타데이터는 `/tmp/previs-handoff`의 메모리 임시 파일시스템에서
처리하고 개발 PC로 전송합니다. 운영 공개 저장은 기존 방식으로 동작합니다.
최종 MP4와 공간 가이드는 `/FileUpload`에 저장되고, 영상 생성 로그 등록 조건을
충족하면 `chatbot_video_create_log.create_video`에는 최종 영상의 공개 URL이 들어갑니다.
별도 에셋·보이스·영화 스튜디오 데이터와 사용량 DB 전송 대기열도 기존처럼 보존합니다.

로컬 파일의 크기·SHA-256과 History 등록을 확인한 뒤 운영에 수신 완료를 알립니다.
전송이 확인된 임시 MP4는 기본 1시간 뒤 정리 대상이 됩니다. 운영 공개 사본은 이 정리의 대상에 포함되지 않습니다. 해당 프리비즈를 참조하는
영상 작업이 진행 중이면 보존합니다. 임시 용량과 정리 유예는
`PREVIS_HANDOFF_TMPFS_BYTES`(기본 4 GiB)와
`PREVIS_HANDOFF_ACK_GRACE_SECONDS`(기본 3600초)로 지정합니다.
수신하기 전에 운영 컨테이너가 중지되면 메모리의 대기 파일이 사라집니다.
기존 운영 파일은 자동 이전·삭제하지 않습니다.

#### 기존 운영 파일 정리

호스트에서 `du -h -d 1 ai_video/runtime | sort -h`로 용량을 확인합니다.
컨테이너 교체 전에 기존 운영의 전송 대기 건을 로컬 History에서 수신하고,
진행 중인 프리비즈·영상 작업이 종료됐는지 확인합니다. 교체 전 보관된
History 자료는 새 임시 저장소의 자동 전송 대상에 포함되지 않습니다.

- `runtime/archive/<작업 ID>-<번호>.mp4`는 로컬 History에서 같은 작업의
  프리비즈가 재생되고 원본과 SHA-256이 일치하는 건을 정리 대상으로 잡습니다.
  로컬에서 해당 작업을 찾을 수 없으면 연결된 작업 메타데이터와 함께 먼저 보관합니다.
- `runtime/video/<작업 ID>/result.mp4`는 같은 작업의 로컬 사본을 확인합니다.
  운영에서 다시 재생해야 하는 건은 `create_video`가 가리키는 `/FileUpload`의
  공개 사본도 실제로 열리는지 확인합니다. 공개 저장 실패로 런타임 경로를 사용하는
  건은 별도 보관합니다.
- `runtime/video/<작업 ID>/work/`의 중간 산출물은 해당 작업과 재시도가
  모두 종료된 뒤 정리 대상으로 잡습니다.

확인한 파일만 경로별로 목록화해 백업 후 정리합니다. 런타임 디렉터리 전체를
지우면 History 메타데이터, DB, 에셋과 스튜디오 데이터에 영향을 줍니다.
별도 공개 저장소 `/FileUpload`는 이 정리 범위에서 제외합니다.


## 코드 구조

| 경로 | 역할 |
| --- | --- |
| [service_app.py](service_app.py) | FastAPI 진입점과 호환 API |
| [scenario/](ai_video/video_higgsfield_jutsu/python_backend/scenario/) | 숏폼 시나리오 생성과 씬·대사 인계 |
| [previs/](ai_video/video_higgsfield_jutsu/python_backend/previs/), [scene/](ai_video/video_higgsfield_jutsu/python_backend/scene/) | 프리비즈 설계 검증, 실행 계약, 컴파일, 복구 |
| [blender_previs/](ai_video/video_higgsfield_jutsu/python_backend/blender_previs/) | Blender 직접 설계 코드 생성·검사 |
| [video/](ai_video/video_higgsfield_jutsu/python_backend/video/) | 공통 영상 API, 작업 준비·제출·조회, 모델 등록 및 Replicate·Muse 어댑터 |
| [integrations/wan.py](ai_video/video_higgsfield_jutsu/python_backend/integrations/wan.py) | Wan 인증, 업로드, 영상 요청·조회 |
| [movie.py](ai_video/video_higgsfield_jutsu/python_backend/movie.py) | 영화 프로젝트 API와 내보내기 |
| [ai_video/jutsu_auth/](ai_video/jutsu_auth/) | Higgsfield OAuth 및 연결 복구 |
| [storage/](ai_video/video_higgsfield_jutsu/python_backend/storage/), [usage/](ai_video/video_higgsfield_jutsu/python_backend/usage/) | 작업·파일 보관, 이력, 사용량 등록 |
