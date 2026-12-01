# Higgsfield 3D Jutsu 인증

기존 `JutsuPythonClient`, `AuthenticationManager`, `OAuthStorage` 공개 인터페이스와
기존 `jutsu_auth.py` 호환 경로를 유지한다. OAuth 프로토콜은 설치된 MCP SDK가 담당한다.

## 책임

- `manager.py`: 백그라운드 연결 점검, 준비 대기, 사용자가 설정한 브라우저 자동 승인 조정.
- `client.py`: MCP 세션 단일 소유자, 도구 탐색, 직렬 호출, 연결만 복구. 원격 변경을 재전송하지 않는다.
- `oauth_provider.py`: SDK 어댑터. 저장 만료 시각·메타데이터 복원, 워커 간 인증 직렬화,
  갱신/브라우저 교환 결과 기록. 갱신 응답에 refresh token이 없으면 기존 값을 유지한다.
- `oauth_flow.py`: OAuth 승인 URL과 일회성 콜백 대기.
- `storage.py`: 기존 SQLite 자격증명·콜백, 절대 만료 시각, 최근 1,000건 이벤트,
  OS 파일 잠금과 브라우저 실행 중복 방지. 원문 토큰은 자격증명 저장소에만 저장한다.
- `connection_state.py`: 안전한 상태 전환·실패 분류·SDK 로그 보호.
- `browser_approval.py`: 설정된 앱·콜백 검증과 기존 브라우저 승인 동작.
- `router.py`: 인증 API.

## 조회

- `GET /api/jutsu/status`: 기존 상태 조회. `statusSource=snapshot`이며 disconnected일 때
  기존 연결 복구를 시도하면 `restoration`이다.
- `GET /api/jutsu/status?check=true`: 실제 연결 검사 요청. `statusSource=probe`.
  `connectionCheck.outcome`은 `passed`, `failed`, `not_ready`, `skipped_busy`다.
  작업 진행 중 점검을 생략한 결과를 성공으로 처리하지 않는다.
- `GET /api/jutsu/events?limit=50`: 최근 인증 처리 기록. limit 1~200.
  `startedAt`, `completedAt`은 Unix UTC 초, `durationMs`는 밀리초다.
  토큰 재사용, 갱신, 브라우저 교환, 콜백, 연결·ping, 도구 실패를 구분한다.
- `lastFailure`는 분류, 재시도 가능 여부, 사용자 조치, 발생 시각만 담는다.
  인증 실패와 세션 해제·네트워크·서비스 장애를 분리한다.

## 복구와 중복 방지

하나의 SQLite 경로를 공유하는 로컬 워커는 같은 OS 파일 잠금을 사용한다.
OAuth 요청 처리 중 잠금을 소유하고, 획득 후 최신 토큰을 다시 읽어 회전된 토큰을 재사용한다.
브라우저는 별도 잠금과 승인 URL의 비가역 지문으로 같은 흐름당 한 번만 시도한다.
잠금은 프로세스 종료 시 OS가 해제하며 비동기 대기는 제한 시간이 있다.
서로 다른 호스트/서로 다른 저장소를 사용하는 서버까지 조정하는 분산 잠금은 아니다.

연결 장애 뒤에는 연결만 복구한다. 응답이 불확실한 `run_python`은 동일 프로젝트·작업 ID의
`get_operation`을 먼저 호출한다. 프로젝트 생성은 기존 `ensure_project`가 목록으로 확인한다.
식별자나 상태를 확인하지 못하면 중단하고 체크포인트를 유지한다. 새 작업을 추측해 만들지 않는다.
저장 설계 재개는 기존 경로를 사용하며 전체 AI 설계를 다시 호출하지 않는다.

## 로그와 호환성

애플리케이션 접근 로그는 별칭 경로를 포함한 인증 콜백 query 전체를 제거한다.
SDK 인증 로그는 원문 예외·검증 값 대신 안전한 진단만 남긴다.
외부 reverse proxy 접근 로그는 해당 인프라에서도 query를 제거해야 한다.
기존 토큰에 만료 시각 정보가 없으면 만료를 추측하지 않고 기존 SDK 인증 경로를 유지한다.
새로 교환·갱신한 토큰부터 절대 만료 시각을 저장한다.
HTTPX는 네트워크 오류를 OAuth generator에 전달하지 않고 닫을 수 있으므로 해당 갱신 이벤트는
원인을 `unknown`으로 남긴다. 바깥 MCP 연결 계층에서 실제 예외가 제공되면 별도 분류한다.

## 검증 구분

회귀 테스트는 실제 저장소·설치된 SDK와 모의 원격 응답으로 갱신·거절·브라우저 전환·동시 요청·
네트워크 복구·기존 작업 조회를 검증한다. 실제 Higgsfield 토큰 만료·브라우저 재승인·
원격 작업 복구 성공과 동일한 검증으로 보고하지 않는다.

실행 결과와 미검증 범위는 [인증 안정화 검증 기록](../audits/jutsu-auth-stabilization-20261201.md)에 기록한다.
