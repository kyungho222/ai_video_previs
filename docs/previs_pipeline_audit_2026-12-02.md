# 프리비즈 생성 파이프라인 실제 코드 검토

검토 기준: 2026-12-02 로컬 작업 트리, HEAD 47b8d17 및 기존 미커밋 변경을 포함한 파일 내용. 프리비즈 요청 접수부터 MP4 저장·반환까지를 검토했다. 최종 영상 생성, 시작 이미지, 에셋 매핑, 인증 내부는 제외했다. 애플리케이션 코드와 설정은 수정하지 않았다.

## 핵심 판단

현재 파이프라인은 AI가 하나의 beats 목록을 만들고 Python이 동작과 카메라 시간표를 함께 만드는 구조다. 동작·카메라를 서로 다른 AI가 독립 설계하는 것이 현재 활성 경로의 주원인은 아니다.

문제는 의미 설계의 표현 범위, Python의 추론·보정 범위, 실행 검증의 보장 범위가 일치하지 않는 데 있다. 특히 다음 사항은 코드와 실제 결과에서 확인됐다.

1. AI Schema에는 카메라의 명시적 촬영 대상 ID가 없다. Python이 행동 주체와 상대를 합쳐 focus를 결정한다.
2. 상대를 향하는 turn 실행 기능은 있지만, 최초 상태의 서로 마주보기를 실제 상대 좌표에 맞춰 보장하는 일반 계약은 없다.
3. 일반 지지면의 축 오류는 경고로 분리되지만, 이후 가림 보정이 그 지지 객체를 보조 소품으로 판단해 숨길 수 있다.
4. 요구사항 검증은 AI가 반환한 목록에 의존한다. 사용자 요청 전체를 빠짐없이 목록으로 옮겼는지는 별도로 보장하지 않는다.
5. runtimeValidation 통과는 가시성·프레이밍·일부 접촉 통과다. 사용자 의미 전체의 구현 완료가 아니다. 코드도 semanticStatus=unknown으로 남긴다.
6. 정상 설계 1회, 런타임 AI 재설계 0회다. 오류 발생 시 로컬 복구와 경고 후 렌더링이 중심이다. HTTP 재시도·모델 fallback은 별도다.
7. 최근 세 작업의 설계 입력 토큰은 약 4,000으로 비슷하다. 사용자 요청보다 고정 지침과 Schema 설명이 입력의 대부분이다.
8. 핵심 회귀 테스트 세 파일은 현재 모듈 경로와 맞지 않아 수집 단계부터 실패한다.

## 근거와 한계

아래 세 완료 작업의 원본 AI 반환, 정규화·실행 설계, 런타임 측정, 사용량 DB를 비교했다.

| 작업 | 요청 길이 | 영상 | 원본 객체·beat | 실행 track·shot | 런타임 검증 | 의미 상태 |
|---|---:|---|---|---|---|---|
| 38b0bb5c | 443자 | 15초 | 3개·4개 | 4개·4개 | passed=true | unknown, 불일치 0건 |
| fb2f9e2c | 344자 | 10초 | 3개·3개 | 5개·3개 | passed=true | unknown, 불일치 0건 |
| 7dd4c36c | 378자 | 15초 | 4개·3개 | 5개·3개 | passed=false | mismatch, 불일치 2건 |

자료: [scene-38b0bb5c-0b82-4996-9d80-026991d75a66.json](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/runtime/archive/scene-38b0bb5c-0b82-4996-9d80-026991d75a66.json), [scene-fb2f9e2c-d427-440b-81a8-90c7b2ec57e9.json](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/runtime/archive/scene-fb2f9e2c-d427-440b-81a8-90c7b2ec57e9.json), [scene-7dd4c36c-ed03-4d1a-93d5-cf1751163b7f.json](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/runtime/archive/scene-7dd4c36c-ed03-4d1a-93d5-cf1751163b7f.json).

38b0bb5c는 보관된 실제 MP4의 0·3·7·12초 프레임도 확인했다. ffprobe 결과는 H.264, 640×360, 24fps, 15.000초, 영상 스트림만 존재한다. 이 프리비즈에는 실제 가창 음성·립싱크가 들어 있지 않다. [38b0bb5c-0b82-4996-9d80-026991d75a66-0.mp4](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/runtime/archive/38b0bb5c-0b82-4996-9d80-026991d75a66-0.mp4).

사용량은 usage-history.sqlite3를 읽기 전용으로 조회했다. 실행 로그는 로컬의 기존 완료 작업 GET API로 조회했다. 외부 AI·원격 장면 실행·재생성은 요청하지 않았다.

과거 AI 요청의 완성된 wire payload와 전체 대화 이력은 이 작업의 보관 JSON에 없다. 따라서 첨부한 요청 JSON은 현재 코드와 저장된 요청을 이용한 신규 작업 조건의 재구성이며, 과거 패킷 원본이 아니다. 과거 실행 서버의 정확한 소스 커밋도 해당 JSON만으로 확정할 수 없다. 코드 동작과 저장된 실행 결과가 일치하는 부분만 사례의 원인으로 연결했다.

## 1. 요청부터 MP4 반환까지

### 1.1 활성 호출 경로

실제 콘솔에서는 [previs-console.js:469](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/public/previs-console.js:469)가 생성 POST를 보내고, followPrevis가 작업 이벤트를 polling한다. 서버의 [app.py:123](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/app.py:123) Service.execute가 execute_job으로 연결한다. Service는 생성 동시 실행 슬롯을 관리하며 기본값은 2개다. 인증 구현 자체는 이번 검토에서 제외했다.

~~~mermaid
flowchart TD
 A[POST /api/previs/generate 또는 /api/chat] --> B[입력·시나리오·수정 기준·길이 결정]
 B --> C[통합 요청 검사 및 결과 캐시]
 C --> D[JobStore.create / 비동기 execute_job]
 D --> E[JutsuAgent.run / workflow.run]
 E --> F[연결·도구 준비 및 요청 검사 캐시 확인]
 F --> G[planning.plan_scene 의미 설계 AI]
 G --> H[응답 추출·정규화·의도 정책]
 H --> I[compile_direction 동작·카메라 동시 시간표]
 I --> J[prepare_execution 객체·관계·지지 상태 보정]
 J --> K[compile_scene 서버 소유 Python 조립]
 K --> L[원격 run_python / Blender 실행]
 L --> M[실행 진단 JSON 회수 및 assess_intent]
 M --> N[현재 장면 render_previs / MP4 회수]
 N --> O[로컬 영구 보관 / complete 이벤트·미디어 URL]
~~~

| 단계 | 파일·함수 | 입력 | 반환·저장 | AI 사용 |
|---|---|---|---|---|
| HTTP 접수 | [previs/routes.py:25](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/routes.py:25) create_previs_router.chat | message, sessionId, sourceJobId, newScene, model, duration, aspect 등 | 202 응답 jobId/sessionId/sceneId/version/baseVersion/duration | 이 함수 안에서 요청 검사 |
| 저장 시나리오 결합 | [scenario/sessions.py:31](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scenario/sessions.py:31) scenario_prompt | 저장된 제목·개요·각 장면 title/prompt | 장면 순서가 포함된 단일 요청 문자열, scenarioTitles | 없음. 시나리오를 새로 생성하지 않음 |
| 길이 결정 | [work_settings.py:10](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/work_settings.py:10) resolve_previs_duration | 신규 사용자 입력, body.duration, 수정 기준 길이 | 2~60초 정수 | 없음 |
| 요청 검사 | [prompt_filter.py:225](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/prompt_filter.py:225) filter_user_prompts | 기준 요청+최신 요청 | 통과 캐시, fingerprint, 정책 generationRules, 사용량 | 통합 admission 생성형 호출 및 별도 moderation |
| 작업·이력 생성 | [store.py:1](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/store.py:1) JobStore.create, scene_brief | 정리된 최신 요청, 기존 세션·기준 작업 | job, session, 최근 history, baseSnapshot | 없음 |
| 비동기 실행 | [previs/jobs.py:12](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/jobs.py:12) execute_job | job, history | 진행 이벤트, media, 저장 결과, 완료·오류 | 직접 설계하지 않음 |
| 실행 진입 | [previs/agent.py:37](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/agent.py:37) JutsuAgent.run → [previs/workflow.py:19](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/workflow.py:19) run | job, history | 결과 message/media/intentQuality | request wrapper가 모델 호출·사용량 관리 |
| 의미 설계 | [previs/planning.py:13](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning.py:13) plan_scene | 요청, 최근 6개 이력, baseline, hints, duration/aspect | rawSceneModelResponse/rawSceneDirection/sceneDirection/sceneDesign | 본 설계 1회. 선택적 누락 필드 보완 1회 |
| 의미→실행 | [common_scene_adapter.py:54](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/common_scene_adapter.py:54) adapt_scene_response → [scene_direction.py:90](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scene_direction.py:90) compile_direction | AI JSON, 사용자 원문, 영상 길이, 제목 목록 | 정규화 JSON, tracks/scenes, 조정 내역 | 대부분 Python. 구조적 누락 leaf만 조건부 AI |
| 실행 준비 | [previs/adaptation.py:8](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/adaptation.py:8) prepare_execution → [common_scene_adapter.py:75](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/common_scene_adapter.py:75) prepare_scene_execution | 실행 설계, relations, 원문 | 최종 sceneDesign, sceneState, relationQuality, 보정·미확정 내역 | 없음 |
| 원격 코드 조립 | [previs/compiler.py:17](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/compiler.py:17) compile_scene → [cloud_python.py:227](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/cloud_python.py:227) prepare_cloud_python | 검증된 실행 데이터 | 서버 소유 Blender 코드+JSON 리터럴+공통 라이브러리 | 없음. AI 생성 Python 실행 구조가 아님 |
| Blender 실행 | [previs/execution.py:33](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/execution.py:33) run_scene → [resources/scene_runtime.py:513](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/resources/scene_runtime.py:513) build_declarative_scene | subjects/background/tracks/scenes | 메시·리그·24fps 키프레임·카메라·측정 결과 | 없음 |
| 진단 회수 | [previs/diagnostics.py:16](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/diagnostics.py:16) validate_payload, read_text_diagnostics | 원격 진단 정보·텍스트 조각 | 해시·길이 검증 후 로컬 실행 진단 JSON | 없음 |
| 의미 표현 검사 | [scene_intent.py:126](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scene_intent.py:126) assess_intent | 의미 설계, 보정된 실행 설계, 런타임 결과, 요청 원문 | coverage/camera/requirements/issues/semanticStatus | 없음 |
| 렌더·회수 | [previs/rendering.py:132](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/rendering.py:132) finalize_current_previs | 확정된 원격 프로젝트와 operation | 기존 MP4 재사용 또는 render_previs 결과 artifact | 없음 |
| 저장·반환 | [previs/jobs.py:79](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/jobs.py:79) execute_job → [store.py:332](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/store.py:332) finish | MP4, 작업 결과 | 영구 MP4, scene JSON, complete 이벤트, /api/jobs/{id}/media/{index} | 없음 |

POST는 MP4를 직접 기다려 반환하지 않는다. 비동기 작업을 만들고, GET /api/jobs/{id}로 진행·완료 이벤트를 읽은 뒤 별도 미디어 URL로 MP4를 가져온다. media 항목에는 name/mediaType/url/expiresAt 및 프리비즈 출처 정보가 붙는다.

### 1.2 입력 제한과 상태

- 요청 본문 16,384바이트, 시나리오 결합 후 message 8,000자 제한이다. 제한에 걸리면 job 생성 전에 HTTP 오류로 끝날 수 있다.
- JobStore는 메모리 SQLite다. 전체 작업 상태·세션 이력과 영구 usage/archive 저장을 같은 저장소로 보면 안 된다.
- 이력은 저장 시 최근 40개, 실행에 최근 20개, 설계 AI에는 그중 최근 6개에서 현재 사용자 요청과 같은 사용자 항목을 제외해 보낸다.
- scenePrompt는 사용자 이력을 모은 요청 스냅샷이다. 수정 요청에서는 이를 최신 request와 구분해 쓴다.
- 성공은 출력 메시지를 반환하고 오류가 없으면 completed가 된다. 의미 상태 unknown이나 품질 경고만으로 failed가 되지는 않는다.

### 1.3 실제 원격 호출과 시간

38b0bb5c의 기존 로그에는 get_preset_instructions 3회, create_project 1회, get_project 2회, run_python 2회, get_operation 8회, query_python 14회, get_artifact 1회가 있었다. run_python 두 번은 장면 구성과 렌더다. query_python 14회는 8,192자 단위 진단 텍스트 회수 경로와 연결된다. 이 조회를 AI 호출 14회로 세면 안 된다.

설계 28.90초, 설계·Python 실행 전체 254.52초, 렌더 원격 대기 85.13초, 파일 저장 1.21초였다. 전체 254.52초를 출력한 두 타이밍 로그는 같은 범위를 감싼 값이므로 합산하지 않는다. 원격 폴링·직렬 진단 회수는 토큰이 아닌 처리 시간 최적화 후보이다.

같은 실행 설계를 현재 compiler와 cloud adapter로 조립해 크기도 측정했다. compile_scene 결과는 UTF-8 78,933바이트, prepare_cloud_python 이후 실제 전송용 코드는 224,668바이트였다. 이는 256 KiB(262,144바이트)보다 작지만, 전체 라이브러리 주입으로 크기가 늘어난다. 이 수치는 저장 작업의 과거 코드 패킷 길이가 아니라 현재 코드 재조립 측정값이다. 원격 Python 코드 바이트와 AI 입력 토큰은 서로 다른 제한이다.

### 1.4 중복·비활성 경로

- route와 workflow가 요청 검사 함수를 두 번 호출하지만, fingerprint·검사 버전·requestedModel이 같으면 두 번째는 캐시를 반환한다. 기준 요청과 이력에서 구성한 텍스트가 다르면 재검사가 생길 수 있다.
- agent._prepare_scene, previs_planning.py의 과거 worker 구성, rendering.camera_quality_feedback/count_scene_review, previs_visual_review.py의 존재만으로 현재 실행된다고 보면 안 된다. 활성 workflow는 plan_scene → run_scene를 직접 호출한다.
- workflow의 previs_output_review 분기 역시 요청 이름에 대한 label 처리일 뿐, 활성 경로가 해당 AI 검증을 호출한다는 뜻은 아니다.
- _connect에서 받은 workflowInstructions와 고정 PLAN_INSTRUCTIONS는 다른 데이터다. 전자는 현재 plan_scene payload에 들어가지 않는다.

## 2. 의미 설계 AI 입력 Payload

### 2.1 실제 조립과 공급사 변환

[previs/planning.py:13](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning.py:13)는 Responses 형식의 model/instructions/input/text.format을 만든다. [model_client.py:19](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/model_client.py:19)가 출력 한도 5,000토큰과 입력 보안 경계를 추가한다. workflow는 검사 결과의 presentation rules가 있을 때만 추가한다.

현재 Gemma 매핑은 [model_mapping.json:138](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/model_gateway/model_mapping.json:138)에서 schema_mode=json_object다. 따라서 [protocol.py:51](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/model_gateway/protocol.py:51) chat_payload는 다음처럼 실제 Chat Completions 형식으로 바꾼다.

~~~json
{
  "model": "google/gemma-4-26B-A4B-it",
  "messages": [
    {"role": "system", "content": "입력 경계 + 조건부 정책 + 설계 지침 + 한국어·정면 규칙 + 필드 계약"},
    {"role": "user", "content": "request/duration/aspect/scenarioTitles/history/baseline/pythonExtractedHints JSON"}
  ],
  "stream": false,
  "max_tokens": 5000,
  "response_format": {"type": "json_object"}
}
~~~

애플리케이션이 strict JSON Schema를 만들더라도 이 Gemma 경로의 공급사 요청은 native strict json_schema가 아니다. Schema의 타입·필수 여부·허용값·범위를 사람이 읽는 필드 계약으로 시스템 메시지에 덧붙인다. 응답의 완전한 Schema 준수는 이후 Python이 검사한다.

현재 코드로 재구성한 전체 메시지·옵션은 별첨 [previs_pipeline_audit_2026-12-02.wire-reconstructed.json](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/docs/previs_pipeline_audit_2026-12-02.wire-reconstructed.json), 전체 반환 Schema는 [previs_pipeline_audit_2026-12-02.schema.json](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/docs/previs_pipeline_audit_2026-12-02.schema.json)에 제공한다. 이 두 JSON에는 인증 헤더·키·서명 URL이 없다.

### 2.2 전달 항목별 검토

| 항목 | 출처·실제 내용 | 목적·사용 | 중복·필수성·Python 대체 판단 |
|---|---|---|---|
| PLAN_INSTRUCTIONS | previs/policy.py, 9,151자 | 좌표·시간·지원 동작·관계·카메라·요구사항·근사 표현의 규약 | 필수 의미 계약이 많음. 다만 지원 enum·필드 규격은 Schema 설명과 중복. 제거보다 역할 분리가 우선 |
| 한국어 분위기 규칙 | creative_policy.py, 223자 | 문화·분위기 기본값 | 실제 언어·텍스트 의미 해석이 필요. Blender 수치만으로 대체 불가 |
| 정면 규칙 | creative_policy.py, 563자 | 요청 없는 기본 카메라 방향 | scene_intent가 Python에서도 강제. AI가 directionEvidence를 반환하게 하는 안내와 실행 기본값의 중복은 정리 가능 |
| 입력 보안 경계 | prompt_filter.guard_model_request | 사용자 데이터와 애플리케이션 지시 분리 | 정책은 유지 대상. 함수는 동일 prefix면 중복 추가 방지 |
| 조건부 presentation | promptFilter.generationRules | 허용된 표현 범위 | 38b0bb5c는 빈 문자열. 항상 고정 크기가 추가되는 것은 아님 |
| request | job.request | 최신 요구, 신규일 때 시나리오 결합 문자열 | 핵심 의미 입력. 그대로 유지해야 함. 수정 때 history와 baseline에 같은 의미가 남을 수 있음 |
| 원본 시나리오 | 별도 완성 JSON이 아니라 scenario_prompt 결과가 request에 포함 | 제목·개요·장면별 지시 | 원본 전체 시나리오 모델 응답을 따로 보내는 구조는 아님 |
| history | 최근 6개, 현재 동일 사용자 요청 제외 | 수정 맥락 | assistant의 일반 완료 메시지까지 들어갈 수 있음. 의미 설계에 필요 없는 완료 문구는 선별 후보 |
| baseline | sceneDirection 우선, 없으면 baseSnapshot 및 sceneDesign | 수정 시 기존 설계 보존 | 수정에 필요. 과거 의미 설계와 history 원문이 겹침. 신규는 null |
| revision | sourceJobId/baseVersion/latestRequest/executedObjectOverrides/rule | 최신 수정 우선 및 실제 크기·위치·yaw 보정 상속 | latestRequest는 request와 중복. 식별자는 Python 작업 추적용 성격이 강하며 의미 모델에는 대부분 불필요 |
| Python hints | object_union.extract_prompt_hints | 사람 수·소품·환경·위치·보존·대상·카메라·금지 문장 후보 | 이미 Python이 추출하나 의미 확정 아님. 원문 문장을 다시 보내므로 중복. 부정·다의어는 AI 판단 필요 |
| 등록 에셋 | 이 plan_scene payload에는 없음 | 해당 없음 | 프리비즈 사람 수·역할을 첨부 이미지에서 자동 확보한다고 가정하면 안 됨. 에셋 매핑 자체는 검토 제외 |
| 지원 동작·카메라 | PLAN_INSTRUCTIONS와 Schema 필드 계약 | 실행 가능한 의미로 반환 | enum은 Python 소유. 구조 설명 중복 축소 가능하나 의미 대응 설명은 필요 |
| JSON Schema | direction_wire_schema | 전체 반환 규격 | 현재 Gemma에서는 약 3,990자 필드 설명으로 변환. 원본 Schema JSON도 함께 중복 첨부되는 것은 아님 |
| executionFeedback | plan_scene의 선택 인자 | 오류 묶음 보정용 | 활성 workflow는 피드백을 넣어 재설계하지 않음. 현재 정상 호출에는 없음 |
| 원격 preset instructions | agent._connect에서 조회 | 연결 준비/과거 경로 맥락 | job에는 있으나 현재 설계 payload에 없음 |

### 2.3 문자 수와 실측 토큰

38b0bb5c 신규 작업 조건 재구성: request 실제 문자열 443자, 직렬화된 request 값 461자, scenarioTitles 43자, hints 389자, history는 [], baseline은 null이다. 사용자 메시지 JSON 전체는 1,019자였다.

| 고정 구성 | 문자 수 |
|---|---:|
| PLAN_INSTRUCTIONS | 9,151 |
| 한국어 규칙 | 223 |
| 정면 규칙 | 563 |
| JSON Schema 직렬화 크기 | 4,191 |
| 실제 Gemma용 Schema 필드 계약 설명 | 3,990 |
| 보안 경계·연결 문구를 포함한 재구성 system 전체 | 15,355 |
| 재구성 user 전체 | 1,019 |

Schema 직렬화 4,191자와 필드 계약 3,990자를 함께 더하면 안 된다. 현재 Gemma wire에는 후자가 들어간다. 한글·영문·JSON의 토큰화가 다르므로 문자 수를 토큰 수로 바꿔 주장하지 않았다.

| 작업 | 통합 검사 입력/출력 | 설계 입력/출력 | 생성형 사용량 합계 |
|---|---|---|---:|
| 38b0bb5c | 840 / 88 | 4,003 / 1,948 | 6,879 |
| fb2f9e2c | 796 / 84 | 4,039 / 1,639 | 6,558 |
| 7dd4c36c | 803 / 87 | 4,006 / 1,961 | 6,857 |

위 합계는 사용량 기록의 생성형 두 호출 합계다. 별도 moderation 요청과 원격 도구 호출 수를 포함한 전체 네트워크 요청 수는 아니다. 항목별 토큰 수는 저장되어 있지 않아 분해 확정할 수 없다. 최근 세 작업에는 누락 필드 AI 보완 기록이 없었다.

hints의 실제 오탐도 있었다. 위치 후보에 “아래 장면 순서대로 숏폼 프리비즈를 만들어 주세요”가 포함됐다. 여기서 ‘아래’는 물리적인 아래쪽 위치가 아니다. Python 추출 결과를 확정 사실로 쓰지 말라는 시스템 안내는 있지만, 원문과 후보의 중복 입력 및 모델 혼동 가능성은 남는다.

### 2.4 재시도와 추가 비용

본 설계 예산 1회와 HTTP 요청 횟수는 다르다. model_client는 일시 HTTP/전송 오류에 자체 재시도를 수행하고, model_gateway.routing은 지원 공급사 실패 시 같은 모델 1회 재시도 후 fallback을 할 수 있다. 두 계층의 재시도 조건은 중첩 가능하다. 정상 최근 세 작업은 설계 사용량 한 건씩이므로 재시도 비용이 있었다고 단정하지 않는다.

입력 검사도 응답 형식 오류 시 1회 형식 보정을 할 수 있다. 부분 필드 보완은 본 설계와 별도 한도이며 fallback을 금지한다. 따라서 ‘설계 1회’가 모든 경우에 외부 AI 1회라는 뜻은 아니다. [model_client.py:48](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/model_client.py:48), [routing.py:297](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/model_gateway/routing.py:297), [prompt_filter.py:312](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/prompt_filter.py:312).

## 3. 전체 AI 반환 규격과 실제 소비

전체 JSON Schema 별첨은 현재 direction_wire_schema 함수에서 직접 추출했다. 모든 object는 추가 필드를 금지하며 wire 규격은 모든 property를 required로 만든다. null 허용과 필드 생략 허용은 다르다. 다만 로컬 DIRECTION_SCHEMA는 과거 응답 호환을 위해 나중에 붙은 일부 필드를 선택적으로 취급한다.

### 3.1 루트와 객체

| 필드 | 타입·제약 | 실제 소비 | 필수·중복 판단 |
|---|---|---|---|
| description | string | 실행 description, legacy plan, 기록 | 보관용 의미 설명. 자체로 애니메이션을 만들지는 않음 |
| subjects | 1~24 객체 | 생성할 모든 대상 | 필수 |
| background | 숫자 3개 RGB | Blender world.color | 사용 중. 상세 조명·환경 의미를 표현하지 못함 |
| beats | 1~40 | 시간·행동·카메라의 단일 원본 | 필수 |
| relations | 최대 48 | 공간·지지 관계 보정 | 중요하지만 빈 배열 허용. 사용자 관계의 누락을 막지 못함 |
| requirements | 배열 | sourceQuote 및 실행 표현 검증 | minItems 없음. 빈 배열이어도 Schema 오류가 아님 |
| subjects[].id | string, 실행 시 고유 ASCII 1~48자 | tracks/targets/focus/측정 연결 | 필수 |
| label | string, 실행 시 최대 120자 | 소품 catalog 선택, 진단 | 의미 이름과 실행 메시 선택을 겸함. 명칭 변화가 메시를 바꿀 수 있음 |
| kind | human/quadruped/bird/prop | 리그·메시 분기 | 필수 |
| shape | box/sphere/cylinder | 미등록 prop 기본 메시 | human에는 직접 사용되지 않음. 전체 객체 공통 필수라 불필요한 human 출력 발생 |
| color | 숫자 3개, 실행 0~1 | prop·animal 재질, human은 보정에서 덮어씀 | human AI 색 출력은 실제로 보존되지 않음 |
| size | 숫자 3개, 실행 .05~20 | human 리그 scale / prop meters | 동일 필드가 서로 다른 의미. AI의 인체 치수와 배율 혼동 위험 |
| position | XYZ 3개, 실행 -50~50, Z≥0 | 최초 root 변환 | 필수 |
| yaw | 숫자, 실행 -720~720도 | 최초 root 방향 | 필수. 상대 좌표에서 자동 유도되는 최초 시선 필드와는 다름 |

### 3.2 beat와 action

| 필드 | 타입·허용값 | 소비·변환 |
|---|---|---|
| card | 정수≥0 | 저장 시나리오의 제목·장면 순서 연결. 제목 목록이 있으면 순서와 전체 card 커버리지 검사 |
| purpose | performance/introduction/wait | 초기 idle 제거·명시 대기 유지 판단 |
| intent | string | shot.description, 순차 root 행동 인식의 정규식 입력, 카메라 정면 대상 보조 판단 |
| weight | .001~100 | 명시 시간이 없는 beat의 상대 시간 비중 |
| seconds | number 또는 null, 최소 1/24 | 원문 시간 증거 확인 후 고정 시간 또는 비율 배분 |
| timingEvidence | string 또는 null | seconds·wait의 원문 근거. 실행 데이터에는 남지 않음 |
| actions | 1~24 | tracks로 변환 |
| actions[].subject | string | 행동 주체 ID |
| action | 아래 공통 enum | 채널·자세 생성 선택 |
| position | XYZ 숫자 3개 | root 이동 endpoint. gesture/vocal 채널에서는 실제 root를 소유하지 않음 |
| yaw | 숫자 | root 방향 endpoint. gesture/vocal에서는 root 회전으로 직접 실행되지 않음 |
| target | string 또는 null | 객체/카메라 참조. 동작별 대상 anchor 계산 |
| faceCamera | boolean | 일단 제거 후, 원문·intent의 카메라 지향 turn에만 다시 설정 |
| role | performer/speaker/observer | camera focus 추론 및 idle speaker→speak. 이후 실행 track에서는 제거 |

지원 action 전체:

~~~text
salute, handshake, push, pull, arms_up, kick_left, stomp_left,
step_side, step_back, foot_tap, idle, speak, walk, run, wave,
wave_both, hand_heart, clap, kick, stomp, dance, raise_hand, point,
reach, hold, slap, turn, crouch, sit, jump, fall, lie_down, fly, move
~~~

이 enum에 있다고 정밀한 의미 구현이 보장되지는 않는다. 예를 들어 speak는 팔 제스처 프록시이고 음성·입 모양은 없으며, push/pull은 팔의 전후 운동이지만 대상 물체의 힘·이동을 자동 생성하지 않는다.

### 3.3 카메라·관계·요구사항

| 필드 | 규격 | 실제 소비·한계 |
|---|---|---|
| camera.framing | wide/full/medium/close | bounds 선택, 거리 fitting, 투영 최소 크기 |
| movement | locked/track/orbit/push/pan | 실행 카메라 분기 |
| azimuth/end_azimuth | number | 월드 기준 카메라 방향, end는 orbit에서 실질 사용 |
| elevation | -45~70도 | 수평 대비 카메라 고도 |
| transition | cut/continuous | 컷 시 스무딩 리셋 또는 구간 간 보간 |
| scope | performers/all | focus 추론. all은 우선 비prop cast 전체이며 모든 환경 소품을 뜻하지 않음 |
| directionEvidence | string/null | 원문에서 검증되지 않으면 정면 기본값 적용 |
| relations[].subject/target | string | 보정 대상과 기준 ID |
| kind | left_of/right_of/behind/in_front_of/supported_by/unsupported | 공간 네 방향 또는 별도 지지 처리. unsupported는 실행 관계 적용 시 경고 경로 가능 |
| scope | initial/entire | initial은 초기 좌표, entire는 모든 track endpoint 범위까지 보수적으로 제한 |
| evidence | string | 일부 지지·초기 착석 보정의 근거. 모든 관계의 원문 일치·의미를 보편적으로 검증하지 않음 |
| referenceFrame | screen/world/object | 최초 카메라, 월드 축, 기준 객체 yaw |
| requirements[].id | string | 진단 식별 |
| kind | camera/action/setting/appearance/dialogue | 검증 분기 |
| sourceQuote | string | 사용자 원문에 실제 포함됐는지 검사 |
| beats | 0 이상 정수 배열 | 원본 beat와 sourceBeat 연결 |
| value | string/null | framing·transition 또는 action enum 일치 검사 중심. 임의 자연어 전체를 실행으로 검증하지 못함 |
| subjects | string 배열 | 요구사항 대상과 focus·track 연결 |

없는 구조 정보: 명시적 camera.focus ID 목록, 최초 posture/gaze target, 몸 방향과 머리 방향의 분리, 일반 행동의 순차·동시 관계 명세, action별 start/end, 의도한 접촉 부위, 표면 anchor, 소유권 전환·해제의 정식 상태, 구조화된 실제 대사·가사·발화 시간, 최종 영상 위임 상태 enum. 일부는 기존 실행 라이브러리가 근사 지원하지만 현재 AI 계약에서 표현하지 못한다.

최근 세 작업 모두 wire상 필수인 timingEvidence/directionEvidence를 생략했다. 38b0bb5c는 총 8개 누락이다. 로컬 호환 Schema와 .get 처리로 정상 수용됐다. null로 반환하도록 요청하는 것과 실제 응답에서 누락을 허용하는 동작이 다르다는 근거다.

## 4. 의미 설계에서 Blender 데이터까지의 변경

### 4.1 변환 단계

| 단계 | 저장 데이터 | 실제 추가·변경·삭제 |
|---|---|---|
| 원본 응답 | rawSceneModelResponse, rawSceneDirection | JSON envelope에서 문자열 추출. 완료 상태 확인. 중복 JSON key 감지는 없음 |
| 명시 축 변환 | normalizedSceneDirection 이전 | size={width,depth,height}, position={x,y,z}를 정확한 배열로 변환. 축이 누락·중복되면 거절 |
| canonical 정규화 | normalizationChanges | RGB·단위·음수 Z·명백한 enum 별칭·dotted field 경로 복원 |
| 의도 정책 | sceneDirection, directionAdjustments | 근거 없는 시간 해제, wait 교정, 정면 기본값, faceCamera 제거·제한, 원문 기반 framing/transition 우선 |
| 시간·focus 컴파일 | sceneDesign | beat→tracks/scenes, start/end/channel/sourceBeat 생성. role/scope/evidence 등 의미 전용 필드는 실행에서 제거 |
| 실행 보정 | sceneDesignBeforeCorrection, serverSceneCorrection, sceneState | 요청 객체 추가, 크기·지지·관계·배경 위치 교정 |
| 원격 실행 입력 | _scene_plan JSON | description/subjects/tracks/scenes/background. relations/requirements는 이 plan의 직접 실행 필드가 아님 |
| 실제 실행 | runtime objectPositions/screenComposition/cameraSamples | 평가된 메시·root·joint·카메라 측정, 가림에 따른 hide_render 변경 |

근거: [scene_response_adapter.py:5](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scene_response_adapter.py:5), [canonical_scene.py:17](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/canonical_scene.py:17), [scene_intent.py:46](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scene_intent.py:46), [scene_direction.py:230](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scene_direction.py:230), [common_scene_adapter.py:75](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/common_scene_adapter.py:75), [previs/compiler.py:17](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/compiler.py:17).

### 4.2 정규화와 의미 변경의 구분

명백한 별칭은 정상 변환한다. 예: walking→walk, person→human, static/fixed→locked, tracking→track, push-in→push, close-up→close, hard-cut→cut. 변경 전후와 허용값을 기록한다. 알 수 없는 행동은 정상 정규화에서 곧바로 idle로 바꾸지 않고 오류로 처리한다.

그러나 로컬 복구는 별도다. [scene_recovery.py:11](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scene_recovery.py:11)는 의미 있는 원본 subject와 beat가 남아 있을 때 잘못된 action을 idle, 잘못된 movement를 locked, framing을 full 등으로 기본 보완할 수 있다. 그 뒤에도 컴파일이 안 되면 [scene_contract.py:194](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scene_contract.py:194) execution_scene가 bounded 실행 데이터를 만든다. 여기서는 다음 변경이 가능하다.

- 알 수 없는 actor의 track 제거, 길이 밖 track 제거, 객체·track·scene 상한 절단.
- 지원하지 않는 action을 move로 대체, 비human의 인체 전용 action을 move로 대체.
- 존재하지 않거나 자기 자신인 target 제거. 이 fallback에서 camera target 유지도 point에 제한된다.
- 동일 채널 중첩은 시작 시간을 이전 종료 뒤로 밀 수 있고, 전체 길이 밖으로 밀린 동작은 빠질 수 있다.
- 유효하지 않은 scene 시간표는 균등 배분, focus가 없으면 전체 객체, framing=full, movement=track 기본값.
- 실행 Schema 밖 의미 필드 제거.

따라서 “모르는 행동을 idle로 만들지 않는다”는 원칙은 정상 경로에는 상당 부분 적용되지만, 생성 지속을 위한 복구 경로에서는 보장되지 않는다. 오류·변경 기록은 남기며 실제 의미 충족으로 확정하지는 않는다.

### 4.3 복합 행동

canonical 정규화는 한 actor의 유일한 root 동작이 있을 때 gesture/vocal의 position/yaw를 그 root 값으로 맞춘다. 같은 root와 겹치는 불필요 idle, 완전히 동일한 action은 제거한다. 서로 다른 대상·값을 가진 동작은 단순 중복으로 지우지 않는다.

동일 actor의 동일 채널 동시 명령은 컴파일 오류다. movement와 posture도 원칙적으로 동시에 바뀔 수 없다. 단, intent에 then/after/이후 등의 정규식 증거가 있고 root 동작이 여러 개이면 같은 beat를 균등 분할한다. 이는 완전히 구조화된 순차·동시 계약이 아니며 자연어 재해석이 남아 있다. gesture/vocal은 그 분할과 별개로 beat 전체를 차지할 수 있다.

### 4.4 JSON 오류 처리

미완성 응답은 status 및 JSON 파싱에서 거절하고, gateway는 유효하지 않은 구조 응답에 재시도·fallback할 수 있다. stream=false이므로 공백 반복을 스트리밍 도중 잘라내는 구조는 아니다. 이 활성 경로에는 runaway_whitespace라는 이름의 전용 조기 중단·원인 분류를 확인하지 못했다.

중복 key는 일반 json.loads를 사용하므로 마지막 값이 앞의 값을 덮는다. 로컬 순수 함수 재현에서 {"action":"wave","action":"idle"}가 {"action":"idle"}로 읽혔다. Schema 검사 전에 손실이 일어나므로 이후 검증만으로 원래 충돌을 알아낼 수 없다. 최근 세 반환에 중복 key가 있었다고 주장하는 것은 아니다.

### 4.5 조건부 AI 보완

[scene_adapter_completion.py:12](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scene_adapter_completion.py:12): 구조적으로 누락된 leaf 최대 6개, 입력 예산 약 6,000자, source 앞 1,200자, 출력 1,200토큰, 작업당 1회다. 전체 객체·행동 배열을 새로 만들지 않는다. 확인된 값은 원문 인용과 일치해야 하며 숫자는 인용에도 나타나야 한다. 보완 후 공통 어댑터로 다시 검증한다.

의미 오해, 이미 존재하지만 틀린 target/yaw, 누락된 전체 행동은 이 보완의 주 대상이 아니다. 최근 세 작업은 이 호출 없이 지나갔다. AI 추가 재설계 없이 실제 보정이 되는 구간과, 경고만 남는 구간을 구분해야 한다.

## 5. 객체 배치와 방향

### 5.1 좌표·크기

- 월드는 XYZ, +Z 위, human root는 발바닥, prop root는 바닥 기준이다.
- +Y가 human 정면이다. yaw=0은 +Y, 양의 yaw는 Z축 회전이다.
- camera azimuth=0은 +Y 쪽에서 대상을 바라본다. yaw 정면을 위한 카메라 기본 방위는 -yaw다.
- 화면 좌표는 실행 측정에서 왼쪽 위 원점 XY와 bbox로 별도 보관한다. 화면 밖 값은 강제로 0~1에 clamp하지 않는다. 투영 존재와 실제 가림 가시성은 분리한다.
- human size는 1.94m 표준 리그 배율이고 prop size는 미터다. human의 max/min 비율이 1.5 초과면 [1,1,1], 그 이하면 Z 배율을 세 축에 동일 적용한다. AI가 키 치수 [1,1.94,1]을 보내면 실제로 [1,1,1]로 바뀐다.
- human color는 ID 정렬 기반의 구분색으로 덮어쓴다. 프리비즈 식별용이며 외형 보존 기능이 아니다.
- 미등록 prop은 label 의미를 해석해 실제 형태를 만드는 것이 아니라 shape의 단일 기본 메시로 생성될 수 있다. 등록 catalog 소품만 복합 형태를 얻는다.

근거: [common_scene_adapter.py:13](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/common_scene_adapter.py:13), [scene_correction.py:8](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scene_correction.py:8), [resources/scene_runtime.py:513](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/resources/scene_runtime.py:513).

### 5.2 서로 바라보기

실제 상대를 향하는 기능은 존재한다. [resources/scene_motion.py:46](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/resources/scene_motion.py:46)에서 action=turn이고 target이 유효 객체이면 현재 상대의 root 경로를 계산하고 atan2(-dx,dy)로 목표 yaw를 계산한다. 단순히 두 객체 yaw를 반대로 지정하는 것보다 정확한 방식이다. 다만 최초 idle/speak 상태를 자동으로 상대 지향 상태로 바꾸지는 않는다.

38b0bb5c의 원본은 man=[0,0,0], yaw=0; woman=[2,0,0], yaw=180이었다. 위치 보정 뒤 man=[3.1,0,0], woman=[2,0,0]이 됐지만 yaw는 그대로다. 실제 sampler와 기존 방향 함수를 이용한 계산에서 상대를 향하기 위한 yaw는 man=90°, woman=270°로, 두 인물 모두 실제 방향과 90° 차이가 났다.

이 작업에는 speak만 있고 상대 target 또는 turn이 없다. faceCamera=true는 일반 speak에서 제거됐다. 최초 ‘마주보기’는 설명에 있지만 실행 명령으로 옮겨지지 않았다. 실제 MP4의 그룹 프레임도 두 인물이 서로를 보지 않는 배치다. 이는 ‘상대 방향 계산 함수가 없다’가 아니라 ‘최초 의미 상태를 그 함수에 연결하지 않았다’는 문제다.

몸과 머리 방향도 독립적이지 않다. runtime은 root yaw를 돌리고 Head/Nose는 자세 높이만 바꾼다. 별도의 눈동자·머리 시선 target 계약은 없다. ‘몸은 카메라, 고개만 상대’는 현재 계약으로 정밀 표현하기 어렵다.

### 5.3 상대 배치

[scene_relations.py:95](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scene_relations.py:95) apply_relations는 화면 관계를 첫 카메라 azimuth 기준 축으로 바꾸고 두 객체 크기에 여유를 더한 gap을 유지한다. world는 고정 축, object는 target yaw 기준이다. entire는 초기 위치와 각 track endpoint를 모은 범위를 이용한다.

한계는 다음과 같다.

- screen entire라도 카메라가 회전한 뒤 각 프레임의 좌우를 다시 계산하는 제약은 아니다.
- 객체 size를 투영한 보수적 envelope이므로 실제 회전된 메시·human 리그의 정확한 폭과 같지 않다.
- initial 보정은 최초 subject 좌표만 옮긴다. 모든 track endpoint를 함께 이동시키는 것은 아니다. 이후 root 동작이 있으면 이전 endpoint로 돌아가거나 기존 관계를 떠날 수 있다.
- 관계 evidence가 원문과 의미상 같은지 보편적으로 검증하지 않는다. 사례에서는 “facing each other”가 left_of의 근거였다. ‘마주보기’를 ‘왼쪽’으로 확정할 이유는 없다.

보정 후 correct_scene를 다시 실행하고 관계 재검사를 한다. 이 기능은 이미 존재한다. 하지만 방향·머리 시선 재계산이나 모든 상태 캐시·접촉·카메라를 통합해서 재검증하는 범용 의존성 엔진은 아니다.

### 5.4 지지면과 최초 자세

[scene_state.py:35](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scene_state.py:35) support_top은 catalog 부품 상단 또는 기본 상단과 size Z로 지지 높이를 구한다. footprint는 support yaw를 역회전한 XY로 검사한다. 이동 지지면·비평면·여러 지지 대상은 unresolved 경고다.

[scene_correction.py:25](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scene_correction.py:25)는 stage처럼 알려진 수평 지지 소품의 명백한 축 뒤집힘을 보정하지만 모든 floor/environment에 적용되는 축 추론은 아니다. common adapter는 높이가 수평 두 축의 최소값보다 2배 넘는 지지면 등을 미확정으로 분류한다. 잘못된 지지면의 높이로 사람을 올리는 것을 피하지만, 올바른 바닥 형태로 복구했다고 볼 수는 없다.

초기 착석은 [scene_relations.py:13](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scene_relations.py:13) prepare_initial_contacts가 원문 증거와 t=0 sit를 이용한다. 사람 수가 정확히 1명일 때만 작동한다. 여러 사람이 명확하게 지정되어 있어도 이 함수는 일찍 반환한다. 반복적인 ‘2인/3인 전용’ 기능 추가 이전에 이 기존 제약의 일반화가 필요하다.

## 6. 행동과 시간 배분

### 6.1 시간의 우선순위

전체 길이는 명확한 전체 영상 길이 수정 요청을 우선 적용하고, body.duration, 기준 작업 길이, 원문에서 찾은 전체 시간, 마지막 기본 5초 순서로 결정한다. body.duration이 있는 신규 요청에서는 오래된 시나리오의 단순 시간 문구가 폼 선택을 무조건 덮지 않도록 추가 조건을 둔다. 행동 자체가 N초라는 문구와 전체 길이 수정은 구분한다. [work_settings.py:10](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/work_settings.py:10).

beat.seconds는 timingEvidence가 원문에 있고 숫자 시간도 일치해야 유지된다. 그렇지 않으면 null로 바꿔 상대 배분한다. 고정 시간을 먼저 예약하고 남은 시간을 weight 합으로 나눈다. 각 구간 최소 1/24초다. 불가능한 시간은 정상 컴파일에서는 오류, 복구 경로에서는 비례 재배분될 수 있다.

### 6.2 도입과 카메라

근거 없는 wait는 introduction으로 바꾸고, 시간 없는 all-idle introduction은 행동 시간표에서 제거한다. 최초 동작은 0초에 시작한다. 다만 도입 카메라 구도는 최대 0.5초의 짧은 첫 shot으로 남길 수 있으며, 그동안 첫 행동은 이미 실행된다.

38b0bb5c 실제 변환:

| 시간 | 동작 | 카메라 |
|---|---|---|
| 0~0.5초 | man speak 시작 | 두 사람 full, 방위 0°, cut |
| 0.5~5초 | man speak 계속 | man 단독 close |
| 5~10초 | woman speak | woman 단독 close, 방위 -180° |
| 10~15초 | 두 사람 speak 동시 | 두 사람 medium |

따라서 이 사례에 3초 idle을 자동 삽입한 흔적은 없다. 첫 소개 beat의 의도·카메라가 합쳐져 남으므로 원본 beat 수와 실제 행동 구간 수는 달라질 수 있다. sourceBeat로 요구사항 연결을 유지한다.

### 6.3 채널·연속성

[scene_contract.py:55](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scene_contract.py:55) action_channel: vocal=speak; posture=sit/crouch/lie_down; gesture=손·팔 동작; 나머지 movement다. [resources/scene_motion.py:85](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/resources/scene_motion.py:85) sample_track는 root에 movement/posture만 적용하고 gesture/vocal을 overlay로 붙인다. 말하거나 손을 흔든다는 이유만으로 위치·방향을 초기화하지 않는다.

sit/crouch/fall/lie_down 자세와 hold/raise_hand/hand_heart/arms_up/point/reach 같은 종료 상태는 일정 범위에서 유지된다. 이동·달리기·점프 등은 기존 착석 상태를 해제한다. 카메라 shot 전환은 actor sampler를 리셋하지 않는다. 컷의 스무딩 리셋은 카메라에 한정된다.

한계:

- action별 독립적인 상대 시작·종료를 AI가 반환할 수 없어 같은 beat 내 동작은 기본 동시다.
- 한 채널의 두 제스처 순서는 beat 분할 없이 표현하기 어렵다.
- 0.15초 gesture blending은 이전·현재 target이 모두 없는 일부 제스처 전환에만 적용된다.
- state.transitions의 rootPosition은 track의 입력 position을 기록한다. vocal/gesture는 root를 소유하지 않으므로 실제 root와 다를 수 있다. 사례의 sceneState man rootPosition=[0,0,0]과 실제 Blender root=[3.1,0,0]은 이 차이다. 실제 위치 판단은 runtime objectPositions/screenComposition을 우선해야 한다.
- 일반 이동은 endpoint 사이 smoothstep 보간이다. 장애물 회피나 상대 목표에 자동 접근하는 경로 계획이 항상 수행되는 것은 아니다.

### 6.4 소품 유지와 협동

hold 대상이 prop이면 실제 손과 대상 중심의 거리 0.08m 이하에서만 grip을 얻는다. 같은 prop의 복수 holder를 지원하고 기존 상대 offset/yaw를 보존해 함께 이동한다. 명시적인 prop root 동작이 시작되면 운반보다 우선해 해제한다. 놓은 prop은 마지막 실제 위치를 이어받는다. 기존 구현을 활용할 수 있는 부분이다. [resources/scene_motion.py:148](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/resources/scene_motion.py:148), [resources/scene_runtime.py:557](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/resources/scene_runtime.py:557).

그러나 ‘던지기/받기/내려놓기’를 직접 표현하는 전용 상태 명령·궤적·해제 조건이 Schema에 없다. move/fall/hold 등의 조합이 제대로 설계되어야 한다. hold는 사람이든 소품이든 같은 동작 이름을 쓰지만, 실제 grip 소유권은 prop에 한정한다. 모든 상호작용이 물리 기반인 것은 아니다.

## 7. 카메라 실행

### 7.1 촬영 대상

[scene_direction.py:260](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scene_direction.py:260) direction_candidate는 performer/speaker와 해당 상대를 focus에 합친다. observer는 기본 주체에서 제외한다. interaction target이 인물이면 shot에 함께 넣고, point의 prop target도 포함한다. close가 아닌 문맥 shot에는 화면 관계의 display prop을 추가할 수 있다. 아무 주체도 없으면 cast 또는 전체 subject로 fallback한다.

장점은 등장 객체 전체를 무조건 촬영하지 않는다는 점이다. 한계는 ‘행동 상대’와 ‘지금 찍을 대상’을 분리하지 못한다는 점이다. 인물이 상대에게 말하며 target을 명시하면 close인데도 상대가 focus에 들어갈 수 있다. 현재 정상 Schema에는 직접 focus를 확정하는 필드가 없다. 기존 focus 실행 기능 자체는 이미 있다.

### 7.2 정면·측면·후면

directionEvidence가 원문에서 검증되지 않으면 기본 정면 azimuth=-현재 주체 yaw로 덮고 orbit도 locked로 바꿀 수 있다. orbit의 원문 문장을 찾아 근거로 복원하는 기능은 있지만, 모든 측면·후면·OTS 표현을 동등하게 복원하는 일반 의미 계약은 아니다. AI가 사용자 측면 요청을 이해했더라도 근거 필드를 누락하면 실행 방향이 기본값으로 바뀔 수 있다. [scene_intent.py:68](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scene_intent.py:68).

한 shot의 기준은 주체별 얼굴 방향과 연결될 수 있으므로 발화자가 바뀌면 0°→180°처럼 카메라가 반대편으로 갈 수 있다. ‘정면’ 기본값만으로 대화 축과 좌우 연속성을 보장할 수 없다. 명시적 fixed world camera를 유지하는 규약과 actor front를 따라가는 규약은 구분해야 한다.

### 7.3 클로즈업과 프레이밍

[resources/scene_runtime.py:111](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/resources/scene_runtime.py:111)는 close일 때 실제 Head 메시를 선택한다. 머리가 없으면 높이 상단 24%와 폭 제한으로 근사하며, medium은 상단 55%를 사용한다. prop은 전체 표면을 대상으로 한다. 카메라는 50mm 렌즈로 고정하고 각도·geometry bounds·화면비로 거리를 계산한다.

프레이밍 투영 검사는 2% 여백 및 최소 화면 크기(close 0.50, medium 0.10, full 0.08, wide 0.03)를 본다. 이는 얼굴 표정·눈을 감았는지·얼굴 방향·단독 피사체의 의미 정확성까지 판단하는 검사는 아니다. 한 축의 max(width,height) 기준 최소 크기이므로 표준 방송 샷 분류와 완전히 같은 기준도 아니다.

### 7.4 이동·전환

| 모드 | 실제 구현 | 제한 |
|---|---|---|
| locked | 해당 구간의 전체 움직임 envelope를 미리 fit. 같은 설정·연속 구간은 같은 잠금 값 재사용 | 프레이밍·바닥 안전 보정과 전환 과정에서 위치가 달라질 수 있음. 이후 drift 검사 |
| pan | origin은 잠그고 현재 focus bounds 중심을 향해 회전 | end_azimuth에 따른 독립적인 사용자 팬 경로가 아니라 주체 추적 pan |
| track | 매 프레임 focus bounds 기반 위치·target 재계산 | 자유로운 임의 waypoint 카메라 경로는 없음 |
| orbit | azimuth→end_azimuth를 시간 비율로 보간 | 고도·반경 독립 궤적 계약은 없음 |
| push | fitting distance에 1.3→1.0 배율 적용 | 지정 미터 이동·세부 speed 곡선은 없음 |

cut이면 이전 pose/velocity를 지우고, continuous이면 최대 0.9초 또는 구간 절반의 bounds 전환 보간과 속도·가속도 제한을 적용한다. 시나리오 card가 바뀐다고 무조건 cut하지 않는다. [resources/scene_motion.py:304](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/resources/scene_motion.py:304), [resources/scene_runtime.py:244](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/resources/scene_runtime.py:244).

프레이밍 확보는 스무딩보다 우선한다. 최대 16번 거리 fit과 바닥 clearance를 적용한다. 이 때문에 실제 jump가 생기면 cameraMotionWarnings에 남지만, cameraQuality가 모든 motion warning을 실패로 합산하지는 않는다. cameraQuality의 주 검사는 projection 실패와 locked drift다. pan/track/orbit/push가 사용자 의도 속도·방향으로 움직였는지 전체 의미를 별도 확증하는 구조는 아니다.

### 7.5 보정 이후

객체·관계 보정 이후 애니메이션과 카메라를 구성하므로 그 단계의 변경 위치는 fitting에 반영된다. 카메라 지향 turn의 후속 yaw 보정은 grip 위치를 조정하고 투영을 다시 측정한다. 그러나 그 이후 모든 객체 관계를 재계산하거나 카메라를 통째로 다시 fit하는 것은 아니다. 카메라 지향 point/reach도 카메라 생성 뒤 두 번째 pass로 적용된다.

## 8. Python 자동 보정별 보장 범위

| 기능·기존 함수 | 실행 조건·변경 | 의도 보존·연쇄 영향 | 재검사·실패 처리 |
|---|---|---|---|
| merge_requested_props | catalog 명사·명시 인원 부족을 탐지해 객체 추가 | 의미적으로 완전한 누락 복구가 아님. 미등록 이름·행동은 못 채움. 추가 객체에 새 동작이 자동 생성되지는 않음 | 24개 초과면 RelationError. prepare_execution은 원래 설계 fallback 가능 |
| correct_scene 인체 | 비균일 scale과 인체 색 교정 | 찌그러짐 방지. 의도한 키 차이·원래 색 손실 가능 | Schema 재검증. 원래 키 의미 검증은 없음 |
| correct_scene 지지·display 축 | 알려진 stage·display의 명백한 축 오류 | label catalog에 의존. 일반 바닥·환경은 빠질 수 있음 | 변경 기록. 미지원은 그대로 또는 경고 |
| prevent_background_intrusions | 보조 wall/curtain/graffiti/neon/truss의 운동 envelope 침범 | 관계가 걸리거나 자체 track이 있으면 이동 금지. 최초 카메라 기준 깊이로 제한 이동 | 보정 범위·겹침 검사. 실패하면 경고·유지 |
| apply/reconcile_relations | 상대 위치 제약 위반 | subject 또는 entire의 endpoint 이동. 고정 root면 오류. 최초 방향·상태 의미는 자동 복구하지 않음 | correct_scene 재호출 및 관계 재검사. 충돌 시 경고 fallback |
| prepare_initial_contacts | 단독 인물의 명확한 초기 착석 | 위치·initialPosture 조정. 명시적인 방향 관계를 무시하지 않도록 보수적 | 복수 인물은 실행하지 않음 |
| resolve_scene_state | usable supported_by | 높이·발 기준 Z·착석 상태 정리 | 이동 지지·여러 지지·범위 이탈은 unresolved 경고. 접지 실제 메시 전체 검증과 다름 |
| IK·grips | point/reach/hold/slap/handshake, 실제 도달 가능한 접촉 | 두 관절 IK로 손 위치 조정. reach 불가면 팔 길이로 제한. grip은 관측 접촉 후 얻음 | hold/handshake 표본 거리 검사. 다른 접촉 전체 검증 아님 |
| 카메라 fit·floor safe | focus 잘림·바닥 침범 | 방향 축을 새로 설계하기보다 거리·높이를 보정. 고도 의미가 달라질 수 있음 | 투영·motion warning. 일부는 경고 상태 렌더 |
| 카메라 지향 turn | 원문+beat 증거와 turn 지정 | actor yaw 및 들고 있는 prop 관계 조정 | 투영 재측정. 일반 상호 응시를 모두 다루지 않음 |
| secondary occlusion | 보조 객체가 주요 피사체 몸을 반복 가림 | 해당 보조 root·하위 메시 hide_render=true. 공간 형태 자체를 고치는 것은 아님 | 가시성이 개선되면 유지, 개선 없거나 재검사 실패면 되돌림 |

현재 활성 공통 어댑터에 모든 사람끼리의 겹침을 물리적으로 해소하는 범용 collision solver가 연결되어 있다고 확인할 근거는 없다. 관계 기반 간격 조정·일부 배경 침범 보정·가시성 fallback이 각각 존재한다. 기능 이름을 묶어 ‘모든 겹침 자동 해결’로 설명하면 과장이다.

### 8.1 바닥 숨김 사례

38b0bb5c:

~~~json
{
  "rawFloor": {"id":"studio_floor","size":[10,0.1,10],"position":[0,0,0]},
  "supportWarnings": 2,
  "unresolvedSupports": 2,
  "secondaryVisibility": {
    "hidden":["studio_floor"],
    "blockedFramesBefore":492,
    "blockedFramesAfter":0,
    "rechecked":true
  },
  "runtimeValidation":{"passed":true},
  "intentQuality":{"status":"unknown","issues":[]}
}
~~~

이 크기는 폭 10m·깊이 0.1m·높이 10m다. 이름은 바닥이지만 실제 기본 메시로는 얇고 높은 벽에 가깝다. stage catalog 축 복구 대상이 아니었고 지지면으로 확정되지 않았다. 이후 런타임 visibility role은 nonprop, focus, 비idle actor, track target만 primary로 올린다. 원본의 supported_by만 가진 환경을 보호하는 분기는 없다. [resources/scene_visibility_policy.py:5](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/resources/scene_visibility_policy.py:5).

실행 준비의 배경 이동 함수는 관계가 있는 객체를 보호하지만, 런타임 숨김 함수는 이 관계 정보를 보지 않는다. 보호 원칙이 두 단계에서 달라진다. 숨긴 뒤 몸 가림은 해결되어 pass가 되지만, 바닥·환경 의미가 유지됐다고 검증한 것은 아니다. [resources/scene_runtime.py:398](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/resources/scene_runtime.py:398).

7dd4c36c에도 stage 숨김이 기록됐다. 따라서 이번 단일 floor 이름만 고치는 것으로는 충분하지 않다. 기존 role 분류와 sceneState/support 관계를 연결해 환경·지지 객체가 공통으로 보호되도록 하는 것이 우선이다.

### 8.2 가림 검사 자체

[resources/stage_motion.py:493](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/resources/stage_motion.py:493) _previs_validate_visibility는 모든 프레임의 카메라→머리·몸통·손 ray를 검사한다. ray_cast 거리를 피사체까지 남은 거리보다 짧게 제한하므로 피사체 뒤 객체를 앞 가림으로 잘못 세는 단순 거리 오류는 아니다.

다만 현재 focus 안의 subject geometry는 통과 대상으로 취급한다. 따라서 투샷의 두 주요 인물이 서로 가리는 현상을 일반 환경 가림과 동일하게 검증하지 못할 수 있다. 또 몸 기준 지점이 모두 막힌 상태의 지속 시간을 중심으로 실패를 판단한다. 얼굴만 부분적으로 가려지거나 중요한 손동작이 가려진 상황 전체를 동일 강도로 실패 처리하지 않는다.

## 9. 실행·품질 검증

### 9.1 실제 확인 항목

| 항목 | 현재 실제 검사 | 보장하지 않는 것 |
|---|---|---|
| 객체 | ID·Schema·참조 유효성, 의미 설계 subject의 실행 존재 | 사용자 원문에서 AI가 빠뜨린 모든 객체의 완전 탐지 |
| 최초 자세 | 일부 초기 sit 보완, 자세 sampler | 모든 인물의 최초 앉음·기댐·누움 의미 검증 |
| 상대 위치 | 관계 적용 및 보정 후 좌표 제약 재검사 | 최종 MP4 전 프레임의 원문 관계·카메라 기준 연속성 |
| 방향·시선 | targeted turn 실행, camera-facing turn 진단 | 일반 상호 응시·머리만 보기·원문 상대 방향의 독립 검증 |
| 핵심 행동 | 기대 track action과 정확한 start/end가 실행 설계에 있는지 | 픽셀에서 실제 행동이 의미대로 수행됐는지. 대부분 명령 표현 검사 |
| 행동 대상 | ID 유효성, 일부 contact·target anchor 실행 | assess_intent의 action 존재 비교는 target 동일성을 직접 비교하지 않음 |
| 행동 순서·시간 | track 비중첩, scene 연속 전체 길이, sourceBeat 및 expected track 시간 | 원문 시점 의미가 AI에서부터 틀린 경우, 실제 몸동작 완성 시점 |
| 동시 행동 | 서로 다른 채널 합성·동일 시간표 | 사용자 원문이 요구한 모든 동시 관계의 완전성 |
| 소유·접촉 | 실제 손 좌표, grip history, hold/handshake 거리 표본 | 전체 접촉 유지율·해제 정확 시점·모든 접촉 유형·왼손 접촉 |
| 촬영 대상 | focus ID 유효성, 행동 주체가 카메라 시간표에 포함되는지 | focus에 있다고 실제 매 프레임 보임·단독 촬영 의미가 맞음 |
| 프레이밍 | 실제 head/상체 geometry 투영, 화면 여백·최소 크기 | 얼굴 정체성·표정·샷 의미 전체 |
| 카메라 방향·이동 | 설계 값 변경 여부, locked drift, projection | 요청한 측면·OTS·팬 의도 및 속도 경로의 독립 의미 검증 |
| 상태 연속성 | sampler 상속, 종료 pose, grip 및 release 위치 | 모든 state 전이가 원문 요구와 일치하는지에 대한 통합 판정 |

### 9.2 pass가 만들어지는 조건

[resources/scene_runtime.py:763](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/resources/scene_runtime.py:763)의 declarativeValidation.passed는 가시성 pass AND cameraQuality matched AND contactValidation pass다. 접촉 검사 대상이 없으면 checks=[]/status=not_applicable/passed=true다. 가시성 결과의 passed 키가 없으면 집계는 기본 true를 사용하므로 checked 상태와 별도로 읽어야 한다. 이는 의도된 ‘해당 없음’이지만 전체 행동 성공 근거로 사용하면 안 된다.

[resources/scene_motion.py:195](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/resources/scene_motion.py:195)의 접촉 검사는 hold/handshake에만 적용되고, 표본 중 0.08m 이내 접촉이 한 번이라도 있으면 observed가 된다. 구간 전체 접촉 비율이나 놓는 순간을 보장하지 않는다. 표본은 카메라·동작 경계와 중간·직전 프레임 등을 고른 것이며 모든 프레임의 접촉 검사는 아니다.

[scene_intent.py:126](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/scene_intent.py:126) assess_intent는 원본 direction에서 같은 컴파일 함수로 expected를 다시 만들고, 최종 design과 비교한다. 변환 과정에서 track/카메라가 사라졌는지는 잘 찾지만, 같은 컴파일 함수 자체가 사용자 의미를 잘못 해석한 경우 독립적인 기준이 되기 어렵다.

action_off_camera는 actor ID가 shot focus에 포함된 시간의 합이다. 실제 픽셀 가시성 검사와 같지 않다. action_missing은 subject/action/start/end 중심이다. target이 잘못 바뀐 상황 전체를 이 검사 하나로 잡을 수 없다.

### 9.3 requirements의 빈틈

- requirements=[]이면 request unknown placeholder를 만들고 semanticStatus=unknown이다. 정상 의미 일치로 처리하지는 않는다.
- 다만 expected scenes가 있으면 coverage=matched일 수 있다. 이는 생성된 설계의 표현 커버리지이지 사용자 원문 전체의 의미 커버리지가 아니다.
- action 요구사항의 subjects=[]이면 all(empty)=true가 될 수 있다. 이것으로 action 의미를 pass로 만들지는 않지만, 미표현 진단이 약해진다.
- camera requirement의 value가 framing 또는 transition이면 실제 cameraQuality matched를 참조해 matched를 부여한다. 단독 close의 subject가 1명이면 focus도 단독인지 추가 검사한다.
- setting/appearance/dialogue는 sourceQuote와 link만 확인할 수 있고 의미는 unknown으로 남는다. 실제 대사·가사 구현 여부를 보증하지 않는다.
- 요구사항 목록을 원문에서 별도로 완성시키는 절차가 없다. 이번 세 작업의 action requirement는 모두 0개였다.

38b0bb5c는 requirements가 camera 4개뿐이다. ‘서로 마주보기’, ‘남녀의 감정적인 가창’, ‘스튜디오 공간’이 필수 실행 검증 목록에 없었다. 기존 카메라 네 조건은 matched였지만 전체 status는 unknown이다. UI의 불일치 0건만 읽으면 사용자 요청 전체가 충족된 것처럼 오해할 수 있다.

### 9.4 상태 표현과 실패 정책

현재 사용 상태는 계층별로 다르다.

| 계층 | 상태 예 | 의미 |
|---|---|---|
| 정규화 | normalized/recovered/failed | 입력 변환·복구 상태 |
| 어댑터 | authored_ready/execution_ready, unresolved 배열 | 구조가 실행 준비됐는지 |
| 관계 | passed/warning | 해당 좌표 제약 적용·복구 결과 |
| state | resolved/inherited/unresolved, warnings | 지지·root 상태의 확정 정도 |
| 카메라·intent | matched/mismatch/unknown | 측정·표현 일치 또는 의미 미확인 |
| 접촉 | observed/missing/unverified/not_applicable | 표본 거리 증거 |
| 작업 | running/completed/failed | 생성·반환 성공 여부 |

‘정확 구현/근사 구현/미구현/최종 위임/검증 불가/검증 실패’가 모든 requirement에 공통 enum으로 연결되어 있지는 않다. 자연어 intent와 warnings로 남는 표현이 많다. 프리비즈 내부에서는 최종 위임을 확정한 별도 공통 실행 상태가 없다.

품질 mismatch는 기록 후 렌더링을 계속한다. [previs/execution.py:121](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/execution.py:121) 및 [previs/rendering.py:305](C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/rendering.py:305)의 render_previs(allow_quality_warnings=True)가 근거다. 7dd4c36c는 runtimeValidation=false/intent=mismatch이지만 실제 MP4까지 생성됐다.

반면 유효한 subject·beat 자체가 없거나, 원격 실행이 실패하거나, operation 식별자가 다르거나, 결과/진단 회수를 검증할 수 없거나, unresolvedValidation 같은 실행 오류가 남으면 전체 작업이 실패할 수 있다. ‘품질 불일치면 항상 중단’도 ‘모든 오류면 항상 완성’도 현재 구현 설명으로는 틀리다.

### 9.5 로그·보관의 범위

원본 반환·정규화·실행·보정·의미 상태는 성공 archive scene JSON에 많이 남아 있다. Blender 진단 JSON은 원격 실행이 성공해 결과를 내보내고 회수가 가능해야 생성된다. JobStore.finish 자체가 모든 성공·실패 직전에 완성된 전 영역 진단 JSON을 새로 쓰는 경로는 확인하지 못했다. 일찍 실패한 요청에는 Blender 실행 진단이 없을 수 있다.

현재 scene archive에는 완성된 AI 요청 body/history가 없고 pythonPromptHints도 별도 보관 필드로 항상 들어가는 것은 아니다. API의 previsDiagnostics에는 Python 추출·보정 정보가 들어갈 수 있으나 archive 스냅샷과 동일하지 않다. “모든 단계가 하나의 JSON에 보존됐다”고 전제하면 원인 비교에 공백이 생긴다.

## 10. 수정 필요 여부와 우선순위

아래는 이번에 수정한 내용이 아니라, 실제 구현과 사례에서 도출한 후속 수정 후보다. 새 모듈·새 AI 단계를 먼저 추가할 필요는 없다.

| 우선순위·항목 | 실제 입력→반환·현상 | 과도·누락·중복·미사용 | 기존 기능 활용 개선 가능성 |
|---|---|---|---|
| P1 최초 방향·상태 계약 | 마주보기 intent + 0°/180° → 상대와 90° 어긋난 실제 root | 최초 facing target·head/body 구분 누락 | face_camera_yaw와 target root sampler를 초기 상태/관계 해석에 연결. 보정 후 각도 재측정 |
| P1 환경·지지 객체 보호 | supported_by floor → support 미확정 → secondary hide → visibility pass | 역할 분류에 support·의미 중요도 전달 누락 | sceneState/unresolvedSupports 및 기존 role 분류·rollback 활용. 기하 복구와 숨김을 구분 |
| P1 요구사항 완전성 | 원문 전체 → camera만 4개 → 불일치 0·unknown | action/방향/초기 상태/환경 목록 누락 | 기존 설계 호출의 requirements와 hints를 연결해 누락·미확인 명시. 검증 AI 호출 추가보다 기존 목록 계약 보완 |
| P1 명시적 촬영 대상 | 행동 주체+상대 → focus 자동 합집합 | camera target 구조 누락 | 기존 실행 camera.focus를 의미 계약에서 명확히 연결. subject/target과 촬영 대상을 구분 |
| P1 현재 테스트 경로 | 테스트 import → ModuleNotFoundError | 현재 배치와 테스트가 불일치 | 기존 테스트의 import·기대 동작을 현재 코드에 맞춘 뒤 회귀 검증. 새 테스트 대량 추가 이전에 복구 |
| P1 보정 후 실행 기준 통일 | subject 위치 변경, vocal endpoint는 이전 좌표 → state와 runtime 위치 다름 | 실행 명령·상태 캐시·측정의 의미 차이 | 기존 sample_track 결과를 상태 진단에 사용. 단순 track.position을 실제 root로 취급하지 않기 |
| P2 복합 행동 순서 | intent 정규식 → root 균등 분할·overlay 전체 구간 | 구조화된 순차/동시·독립 시간 누락 | 기존 채널·beat·sourceBeat 사용. 정상 경로와 recovery의 동작 손실을 구분 기록 |
| P2 복구 의미 손실 | unknown action/target → idle/move/null/track 제거 | 생성 지속과 의미 충족의 혼재 가능 | recover_scene/execution_scene의 before/after와 requirement 상태 연결. 근사·미구현을 실행 준비와 분리 |
| P2 접촉 품질 | hold/handshake 표본 중 한 번 도달 → observed | 유지율·양손·해제 시점 누락 | 기존 joints/contacts/grip_history로 시간 구간 평가. 새로운 의미 AI 없이 확장 가능 |
| P2 카메라 증거·축 연속성 | evidence 누락 → 정면·발화자별 방위 변경 | 측면·후면 증거 복원과 고정 월드 카메라 의미 부족 | directionEvidence, sourceQuote, 기존 locked envelope/shot sampling 활용 |
| P2 인체 배율·일반 지지 축 | [1,1.94,1], [10,.1,10] → canonical 인체/미확정 바닥 | 인체 단위·지지 형태가 같은 숫자 배열에 과의존 | 명시 축 정규화와 catalog support_top 재사용. 사람은 배율·키 의도를 구분 |
| P2 JSON key 충돌 | 중복 action key → 마지막 값만 남음 | 파싱 단계 충돌 진단 누락 | 기존 extract_scene_object 경계에서 감지 가능. 신규 AI 호출 불필요 |
| P2 입력 중복 | 443자 요청 → system 약 15,355자 | enum·좌표·정면 지침 중복, human color/shape/faceCamera, 완료 이력, request와 revision.latestRequest | 기존 PLAN_INSTRUCTIONS·wire contract·history 선별 정리. 필수 의미·정책은 유지 |
| P3 처리 시간·관측성 | 진단 query 14회, 입력 wire 미보관 | 큰 측정치 회수 비용, 요청 구성별 크기 기록 부족 | 기존 chunk/cache/diagnostics 기능 활용. AI 토큰 비용과 별개로 관리 |

### 10.1 기존 테스트와 이번 검증

관련 테스트는 scene_direction, common_scene_adapter, scene_state, server_scene_correction, scene_relations, camera_projection_checks, scene_interactions, actor_object_state, pointing_direction, previs_intent, scene_recovery, scene_adapter_completion, remote_scene_execution 등에 이미 존재한다. 테스트의 존재와 현재 통과는 별개다.

이번에는 구현 변경 없이 다음 수집 검사를 실행했다.

~~~powershell
C:/Python314/python.exe -X utf8 -B -m pytest -p no:cacheprovider --collect-only -q tests/previs/test_scene_direction.py tests/previs/test_scene_state.py tests/previs/test_previs_intent.py
~~~

결과: 수집 오류 3개, 수집된 테스트 0개, 종료코드 1. 없는 contracts.scene_contract, previs.planning.scene_state 및 previs.planning.scene_direction 경로를 참조한다. 현재 planning은 package가 아니라 planning.py 모듈이다. Python 3.14와 설치된 Pydantic V1 관련 경고도 있었지만, 위 세 수집 실패의 직접 원인은 모듈 경로다.

추가로 실행한 검증은 저장 JSON 읽기, Schema 필수 필드 비교, read-only 사용량 조회, 현재 순수 sampler를 이용한 90° 방향 오차 재현, 중복 JSON key 파싱 재현, 기존 MP4 ffprobe 및 네 시점 프레임 확인이다. 전체 테스트 통과나 새 MP4 재생성을 주장하지 않는다.

### 10.2 우선 적용 범위 판단

가장 영향이 큰 것은 프롬프트의 길이보다 최초 상태·대상·환경 중요도가 의미 설계에서 실행·검증으로 일관되게 이어지지 않는 부분이다. 이미 존재하는 방향 함수, camera.focus, support state, runtime joints/positions, sourceBeat, requirements를 연결하는 방향이 우선이다.

입력을 줄이더라도 이러한 필수 연결 정보는 남아 있어야 한다. 고정 지침 축소와 무관하게, 생성 성공·기하 검증·의미 준수의 결과를 별개로 기록해야 사용자가 프리비즈 결과를 신뢰할 수 있다.
