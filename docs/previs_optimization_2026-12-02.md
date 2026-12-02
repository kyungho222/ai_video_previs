# ⑤-A/B 프리비즈 용량 및 진단 전송 최적화 결과

2026-12-02. 기준은 이번 작업 시작 시 보존한 코드와 기존 ④ P0 작업 상태다. 이전 dirty 변경을 되돌리지 않았다. 이번 제품 수정은 아래 세 파일뿐이며 최종 영상·인증·시나리오 AI 프롬프트는 변경하지 않았다. 서버 재시작·배포·커밋·푸시도 수행하지 않았다.

## 수정 파일과 책임

- `ai_video/video_higgsfield_jutsu/python_backend/cloud_python.py`: 기존 prepare_cloud_python 내부 공통 라이브러리의 보수적인 AST 의존성 선택.
- `ai_video/video_higgsfield_jutsu/python_backend/resources/cloud_prelude.py`: 기존 진단 exporter의 무손실 zlib/base64 Text 저장 및 원본/전송 메타데이터.
- `ai_video/video_higgsfield_jutsu/python_backend/previs/diagnostics.py`: 기존 Text 조회/캐시 경로의 압축 복원, 크기/해시/문자 수/리비전/청크/operation 검사와 조회 시간 기록.

테스트는 기존 ignore 정책에 따라 `tests/previs/test_optimization_local.py`, `tests/blender_optimization_local.py`, `tests/remote_optimization_smoke_local.py`에 로컬 저장했다. 이 보고서와 계획 문서는 추적 가능한 docs 파일이다.

## ⑤-A 분석 및 선택 방식

최신 듀엣 compile_scene 결과 **115,657바이트** 중 리소스 소스는 scene_motion 30,002 / scene_props 10,275 / scene_visibility_policy 8,918 / scene_runtime 59,824바이트다. 장면 JSON은 **6,463바이트**이며 나머지는 import/JSON literal/운영 exporter 래퍼다. 데이터와 코드의 문자 이스케이프 차이 때문에 단순 JSON 크기와 literal 크기가 완전히 같지는 않다.

기존 prepare_cloud_python은 9개 라이브러리 약145.7KB를 매번 넣었다. 함수/클래스 정의 98개는 이름 중복 없이 각 1회 들어가므로 동일 함수 중복 삽입보다 미사용 기능 일괄 포함이 원인이었다. 이번 듀엣은 그중 25개 정의를 유지한다. scene의 동작·배치·카메라·검증·장면 데이터는 그대로다. 동물이나 차량 이름을 보고 파일을 제거하는 규칙은 추가하지 않았다.

선택기는 기존 생성 코드 전체에서 이름과 정적 문자열 참조를 수집하여 함수, 클래스, 상수, import, 레지스트리 콜백의 전이 의존성을 구한다. 모든 import, 할당, 기타 최상위 실행문과 클래스 및 데코레이터를 보존하여 초기화/등록 순서를 유지한다. 같은 이름이 여러 번 정의되면 해당 공급자를 원래 순서대로 보존한다. 함수 내부의 조건 분기는 장면 정보로 임의 제거하지 않는다. 다른 리소스의 helper도 같은 전이 집합으로 유지한다.

문자열 키가 확정된 globals().get/인덱싱은 연결한다. 변수 키, namespace 별칭, eval/exec, __import__, __globals__/__dict__ 노출, builtin namespace 우회 및 불명확한 소스 조회는 전체 라이브러리 보존으로 돌아간다. inspect 소스 조회용 기존 지원도 유지한다. 소스 조회 복사본은 최신 듀엣에서는 생성되지 않았다. 독립 코드 리뷰에서 발견된 함수 __globals__ 우회 누락을 수정하고 회귀 테스트를 추가했다.

### 운영 래퍼와 장면 데이터를 포함한 UTF-8 크기

|사례|기존|변경|잔여 바이트|여유|
|---|---:|---:|---:|---:|
|최신 듀엣 01160ef3|261,392|142,502|119,642|45.64%|
|이전 듀엣 d94c5c21|261,405|142,515|119,629|45.64%|
|착석 토론 c1f513e5 복구 계획|261,077|142,187|119,957|45.76%|
|저장 동물 장면의 기존 계약 정규화 결과|258,588|139,698|122,446|46.71%|
|인물·동물·차량 사물 혼합|259,123|140,233|121,911|46.51%|

기존 차량 showcase API 번들은 145,788→19,000, 기존 동물 showcase API는 145,807→23,511바이트다. 이 둘은 직접 API 루트 회귀이며 위 compile_scene 운영 장면과 구분한다.

### 큰 장면과 단계 분할

40개 씬에 유효 범위 내 긴 한국어 설명이 있는 경우 최적화 뒤에도 262,144바이트를 초과할 수 있다. 전체 문자열/데이터가 보존된 채 원격 프로젝트 변경 전에 명확히 중단되는 회귀를 확인했다. 10~15% 목표는 이번 기준 장면에서 초과 달성했으나 모든 미래 장면의 크기를 보장하지 않는다.

기존 run_python은 revision/expectedSceneSequence/operationId를 관리하지만, build_declarative_scene의 rigs 등은 단일 Python 호출의 지역 상태다. .blend 커밋이 다음 호출에서 Python 함수/지역 변수까지 유지한다는 계약은 확인되지 않았다. 따라서 문자열을 쪼개 단계 실행하는 경로는 추가하지 않았다. 추후 분할에는 기존 실행 단계 상태와 복구 계약을 먼저 확정해야 한다. 이번 초과 처리는 기존 명시적 실패이며 검증이나 동작을 삭제하지 않는다.

## ⑤-B 제한·전송 방식

262,144바이트 Serialized result 오류는 기존 운영 기록으로 확인된 결과 직렬화 제한이다. 8,192문자는 서비스가 지정한 청크가 아니라 서버의 자체 안전값이었다. 미디어 아티팩트의 실제 지원 형식은 PNG/JPEG/MP4이며 JSON은 기존 운영에서 거절됐다. 지원되지 않는 파일 전송을 다시 도입하지 않았다.

기존 Text 경로에서 진단 전체를 compact JSON으로 한 번 직렬화하고 UTF-8→zlib(level6)→base64로 저장한다. 압축이 이득이 없으면 plain Text를 유지한다. raw JSON의 chars/bytes/SHA-256과 압축 전송의 encodedChars/encodedBytes/SHA-256을 따로 관리한다. 서버는 제한된 길이로 압축을 해제하고 원본 해시를 검사한 뒤 기존 JSON을 캐시한다. requirements/④ 검증용 샘플을 선택적으로 빼지 않는다.

기존 plain Text와 기존 inline/artifact-shaped 결과를 계속 읽는다. plain 청크는 16,384문자로 올리되 비 BMP 문자가 JSON에서 문자당12바이트로 이스케이프돼도 결과 한도에 여유가 있도록 했다. 압축 base64는 JSON에서 이스케이프되지 않는 ASCII라 **196,608문자**를 사용한다. 폴링/외부 래퍼 여유를 남긴 자체 값이며 서비스 한도를 늘린 것이 아니다.

누락·중복·순서 오류는 offset/length, 전송 해시, 원본 해시로 검출한다. operationId/projectId/revision을 확인하며 잘림·복원 크기 초과·잘못된 encoding은 실패한다. 캐시도 원본 바이트/해시/문자 수를 검사한다. query count, 각 호출의 seconds, 전송 문자 수, cache hit을 sceneDiagnosticsRef.transfer에 기록한다. 병렬 조회는 도입하지 않았다.

### 같은 보관 진단 원본의 무손실 비교 (로컬 zlib)

|원본|원본 bytes|압축 base64 bytes|기존 Text 조회|변경 조회|
|---|---:|---:|---:|---:|
|01160ef3|250,625|13,028|31|1|
|c1f513e5|257,265|13,664|32|1|
|d94c5c21|203,673|10,272|25|1|

원본 bytes/해시/JSON 값은 보존했다. 이는 보관된 원본 비교이며 아래 새 Blender 실행에서 생성한 진단 크기와 혼동하지 않는다. 새 실행은 phaseTiming 값의 숫자 길이가 달라져 원본 크기가 1바이트 정도 달라질 수 있다. 플랫폼 zlib 버전에 따라 압축 크기도 달라질 수 있지만 원본 복원 해시는 일치해야 한다.

## 실제 원격 조회 시험

초기 연결된 커넥터 get_project는 PROJECT_AUTHORIZATION_CONFIGURATION_INVALID를 반환했다. 이후 로컬 서버가 사용 중인 만료되지 않은 access token을 SQLite 읽기 전용으로 읽어 기존 MCP endpoint에 접속했다. 토큰 갱신/저장 및 인증 파이프라인 변경은 없었다.

최신 듀엣 프로젝트의 revision=2, sceneSequence=0을 확인하고 임시 query_python 2건을 실행했다. query 변경은 커밋되지 않는다.

1. 기존 committed 진단 Text를 압축해 반환: 원본 **250,625바이트→12,796문자**, 조회 operation 1회, 조회+폴링 왕복 **13.293초**. 원본 SHA-256 및 전체 JSON 복원 확인.
2. 실제 운영 prepare_cloud_python 번들에 시험용 결과 조회 래퍼를 붙여 **142,626바이트**를 전송: 임시 장면 구성과 새 exporter 정상 실행, 결과 복원 확인. 왕복 **12.497초**. 실제 반환 진단은 시간 계측을 제외하면 기존 원격 결과와 완전히 동일했다.

성공 도구 호출은 query_python 2회 / get_operation 폴링 2회 / get_project 2회다. run_python mutation 0회, 외부 AI 호출0회. 종료 후 revision=2, sceneSequence=0, activeOperationId=None으로 원본 프로젝트 상태 유지 확인. 처음 실패한 커넥터 조회1회 및 샌드박스 연결 시도는 성공 호출과 구분한다.

이 시험은 운영용 코드 전송·실제 Python 실행·압축 결과 반환의 원격 확인이다. 전체 프리비즈 생성 요청, 새 프로젝트 커밋, MP4 렌더링, 운영 run_scene→load_scene_diagnostics의 끝까지를 재실행한 시험은 아니다. 실제 loader는 아래 로컬 도구 모의·오류 검증에서 확인했다.

기존 전체 생성 **355.92초**, 진단 조회 **236.783초**에 대해 이번 원격 압축 읽기 시험은13.293초였다. 새 전체 생성시간은 **미측정**이며 뺄셈 추정치를 실제 개선시간으로 보고하지 않는다. 실제 신작 실행 시 기존 pipelineTiming.diagnostics_transfer와 전체 타이밍으로 확인할 수 있다. Blender 자체 실행시간도 단일 로컬 전후 측정값일 뿐 통계적인 성능 개선율은 주장하지 않는다.

## 회귀 결과

- Python 기존1~4 회귀99개 + 이번 최적화27개 = **126개**. 전체 저장소 테스트를 뜻하지 않는다. 과거 삭제된 모듈 경로를 참조하는 테스트 파일은 이 범위에 포함하지 않았다.
- 실제 Blender 전후 비교 **7쌍**: 기존 듀엣, 착석 토론 복구 계획, 최신 듀엣, 저장 동물 계획, 혼합 계획, 기존 차량 API, 기존 동물 API.
- 위 장면의 객체 위치/방향/소유/카메라/가시성/환경/접촉/연속성/④용 측정 데이터는 phaseTiming을 제외한 전체 JSON이 일치했다. 두 직접 API 사례는 결과와 실제 메쉬 정점/월드 행렬을1/24/48프레임에서 비교했다.
- 동물 보관 계획의 구형 parts 필드는 현재 계약에서도 거절되는 데이터이므로 기존 execution_scene 정규화를 전후에 동일하게 적용했다. 이 최적화에서 새 객체 해석 규칙을 추가하지 않았다. 혼합 장면은 그 계획에 인물/차량을 추가한 합성 회귀이며 과거 차량 원본 AI 응답이 발견됐다고 주장하지 않는다.
- 명시적 정면/측면/후면, 월드/대상 상대 각도, 의도적 가림, 회전 그룹, 착석, 독립 머리 회전 **9건** 실제 Blender 회귀 통과.
- 정상 경로/크기 오류 복구/실행 조건 보존/보정 이력/필수 측정 누락 회귀 유지. 혼합 장면의 기존 가림 경고도 동일하게 남았으며 최적화가 품질 오류를 고친 것으로 보고하지 않는다.
- 압축 다중 청크, 비 BMP Unicode, 캐시, 잘림/해시/리비전/operation 오류, 복원 크기 제한, namespace 우회, 렌더 루트, 용량 초과 사전 차단 검증.
- Python3.11 문법 parse 및 git diff --check 통과. 호스트3.14의 기존 Pydantic V1 경고는 남아 있다.

## 보존 근거와 남은 범위

`ai_video/runtime/optimization-20261202/`의 baseline, cases.json, blender-summary.json, metrics.json, dependency-summary.json, remote-summary.json, remote-equivalence.json, 각 result.json 및 로그를 보존했다. 기존 archive/History/MP4를 덮어쓰지 않았다.

⑤-C AI 입력·반환 구조는 이번 우선 작업에서 변경하지 않았다. ④ P1의 자료 객체/잘못된 의미 관계/도구 손 연결 잔여 오류도 이번 최적화 대상이 아니다. A/B 용량 여유와 무손실 실행을 확인했으므로 이 다음 단계에서 다룰 수 있다. 서버 재시작은 하지 않았으므로 실행 중인 서버 프로세스가 새 코드를 사용 중이라고 보고하지 않는다.
