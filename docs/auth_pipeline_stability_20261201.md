# 인증 안정성 검토 및 수정 결과

2026-12-01. Higgsfield OAuth와 Gemma/Wan API 키 분리 유지.
외부 OAuth 서버 접속, 브라우저 로그인, 프리비즈/영상 생성 요청은 실행하지 않았다.
설치된 MCP SDK의 실제 인증 코드를 HTTPX MockTransport로 실행하고,
MCP 세션만 모의 구현해 연결 종료 및 도구 검증을 확인했다.

## 결과

| 확인 항목 | 결과와 범위 |
| --- | --- |
| 서버 재시작 후 OAuth 재사용 | 동일 SQLite를 새 storage/provider에서 열어 유효 토큰 재사용 확인. 실제 운영 서버 재시작은 수행하지 않음 |
| 액세스 토큰 만료 | 절대 만료 시각 저장·복원 추가. 기존 SDK에 자동 갱신을 계속 위임 |
| 갱신 실패 | invalid_grant 모의 응답에서 SDK 브라우저 인증 전환 확인. 408/429/5xx 및 네트워크 장애는 기존 토큰 보존, 로그인 실패와 구분 |
| 토큰 회전 | 새 refresh token 제공 시 저장. 제공하지 않는 정상 갱신 응답은 기존 refresh token 유지 |
| MCP 종료 | disconnected 상태 반영 및 다음 안전한 호출에서 재연결. 기존 background 유지 관리도 사용 |
| 필수 도구 | 재연결된 세션에서 다시 조회. 필수 도구가 없으면 unavailable로 중단하며 장면 변경 재전송 없음 |
| 동시 복구 | 기존 asyncio 잠금 유지. 같은 OAuth DB를 공유하는 같은 호스트 프로세스 사이 OS 잠금 추가. 두 provider의 동시 만료 시 갱신 1회 확인. 다른 프로세스와 잠금 공유·강제 종료 후 해제 확인 |
| 생성 중 만료 | 다음 호출은 재인증 완료까지 대기. 진행 호출의 인증 대기 시간과 도구 응답 시간을 분리. 성공한 호출 결과를 그대로 반환 |
| 기존 프로젝트/operation | 장면 변경 응답이 불명확하면 재연결 후 기존 projectId/operationId로 get_operation 조회. 변경 명령은 1회. 조회 결과 ID도 검증 |
| AI 및 완료 작업 재사용 | 위 복구 경로는 AI 설계나 생성 루프를 다시 호출하지 않음. 기존 결과 및 실행 중 operation 조회부터 이어감. 서버 재시작 후 모든 프리비즈 작업 자동 재개를 보장하는 변경은 아님 |
| 브라우저 자동 승인 | 로컬 설정 해석 결과 ON, 프로필 미설정. 따라서 실제 자동 승인 실행 불가. status에 설정 여부와 가용 여부를 분리하고 수동 로그인 필요 표시 |
| OAuth 저장 보안 | SQLite JSON 저장이며 암호화 없음. 비-Windows DB/잠금 파일 0600. Windows는 기존 ACL 상속; 아래 한계 참조. Git 제외 확인 |
| 외부 사용자 및 작업 접근 | 로컬 앱에는 사용자 principal 검증 및 사용자별 작업 소유권 검사 없음. Host/Origin 및 UUID는 사용자 인증 수단이 아님. 운영 프록시 인증은 저장소만으로 확인 불가 |
| Gemma/Wan 오류 | API 키 오류 로그에 provider와 HTTP 401/403 구분. WanError에 status_code 보존. Higgsfield 재인증 호출하지 않는 테스트 통과 |

## 확인된 문제와 수정

기존 인증 테스트 최초 33개 실패를 확인했다. 단순히 과거 테스트의 모듈 구조를
복원하지 않고 기존 jutsu_auth.py/manager.py를 유지했다. 현재 단일 디렉터리
backend로 옮겨진 remote_tools 테스트 import 2곳을 현재 경로로 수정했고,
갱신 거절 테스트도 기존 클라이언트 콜백을 직접 사용하도록 변경했다.
assertion은 약화하지 않았다.

- OAuthStorage: 토큰과 절대 만료 시각을 하나의 DB 트랜잭션으로 저장.
  안전한 인증 이벤트 최대 1,000개 보존. 같은 DB를 사용하는 프로세스의 갱신 및
  브라우저 승인 중복을 OS 잠금으로 방지. 기존 tokens/client 테이블 형식 유지.
- oauth_provider.py: SDK subclass만 추가. 인증 코드 교환·갱신·재인증 알고리즘은
  SDK 재사용. 프로세스 간 회전 토큰 최신값 재조회, 만료 시각 복원 및 일시 장애 분리.
- JutsuPythonClient: 재인증 중 대기, 도구 완료 후 연결 상태 복구,
  종료 시 stale connected 상태 제거, 안전한 구조적 오류 분류.
- remote_tools.py: 불확실한 장면 변경은 동일 명령 재전송 없이 기존 operation 조회.
  operationId가 없거나 조회 결과 ID가 다르면 성공 처리하지 않음.
- manager.py/routes.py: 현재 상태와 명시적 연결 검사 분리, 자동 승인 설정과
  실행 가능 여부 분리, 안전한 인증 이벤트 조회 추가.
- browser_approval.py: 실제 콜백 완료의 성공값을 관리자에게 반환하도록 보완.
- service_app.py: 콜백 경로의 쿼리를 access log에서 제거.
- connection_state.py: 인증/권한/세션 종료/네트워크 오류를 본문 없이 분류.
  SDK의 OAuth 예외 로그가 응답 본문·토큰 값을 출력하지 않도록 필터 적용.
- model_client.py/wan.py: API 키 인증 오류의 공급사/HTTP 상태를 보존.

## 로그 및 진단

- `[previs-auth] event=token_reused`: 저장 토큰 로드/재사용 시도. 서버가 토큰을
  승인했다는 판정이 아니며 expired_refresh_needed 사유가 있으면 갱신 필요.
- `token_saved`, `token_refresh`, `browser_authorization`, `callback`,
  `tools_verified`, `connection`, `reconnect`, `reauthentication_completed` 이벤트.
- HTTPX가 네트워크 오류를 OAuth generator에 전달하지 않고 닫은 경우
  token_refresh 사유는 unknown으로 남고 바깥 연결 이벤트에서 network_error 분류.
- `GET /api/jutsu/status`: 기존 현재 상태 응답에 가용성 정보 추가.
- `GET /api/jutsu/status?check=true`: 명시적 연결 점검. 실행 중 도구가 있으면
  skipped_busy로 표시하며 ping 통과로 위장하지 않음.
- `GET /api/jutsu/events?limit=100`: 안전한 메타데이터만 조회, 범위 1~200.
- `[previs-auth] 기존 operationId로 상태 조회부터 재개 · AI 재설계 없음`.
- `[api-auth] provider=gemma ... HTTP=401/403`: OAuth가 아닌 API 키 점검 대상.

토큰·코드·state·승인 URL·요청/응답 본문을 인증 이벤트에 넣지 않는다.
콜백 access log와 SDK 예외 로그의 비밀값 제거도 테스트했다.

## 검증

`auth-audit-baseline.txt`: 최초 인증 테스트 33개 실패.
`auth-audit-verification.txt`: 인증 및 기존 프리비즈 기간/진단/모델 오류 로그
회귀 테스트 **86 passed in 3.85s**.

```powershell
C:/Python314/python.exe -B -m pytest tests/test_auth_current_pipeline.py tests/test_jutsu_reauthentication.py tests/test_auth_stabilization.py tests/shared/test_model_error_logging.py tests/test_scene_diagnostics_artifact_local.py tests/test_scene_diagnostics_chunks_local.py tests/test_previs_duration_local.py -q -p no:cacheprovider
```

실제 SDK: 저장 토큰 재사용, 만료·회전, 갱신 실패/503/네트워크 장애,
동시 갱신, 재인증 코드 교환 검증. 가짜 MCP 세션: 생성 중 재인증,
연결 종료, 도구 재검증, 동일 operation 조회, 변경 명령 중복 방지 검증.
현재 코드와 테스트 AST 파싱 및 git diff --check도 확인.

## 남아 있는 한계

1. 실서비스 토큰의 수명·권한, 실제 브라우저 로그인 및 실제 MP4 연속 생성은
   검증하지 않았다. 현재 로컬 9000 포트에서 실행 중인 서버는 확인되지 않았다.
2. 프리비즈 JobStore는 메모리 기반이다. 인증 정보와 일부 보관 결과가 남는 것과
   진행 중 프리비즈의 모든 단계를 프로세스 재시작 후 자동 재개하는 것은 다르다.
   이 작업에서 저장소와 전체 실행 엔진을 재개발하지 않았다.
3. operationId 없는 변경 명령의 응답 유실, provider_id 없는 영상 생성 응답
   유실은 원격 실행 여부를 확정할 수 없다. 자동 재호출하지 않는다.
   기존 영상 저장소는 submitting 상태와 provider_id를 구분한다.
4. OS 잠금은 같은 호스트/같은 공유 DB 파일 기준이다. 여러 호스트나 각자 다른
   DB 파일을 사용하는 배포의 전역 복구 잠금으로 주장하지 않는다.
5. Windows ACL 확인 결과 소유 사용자/SYSTEM/Administrators 외 별도 SID 권한도
   존재한다. 해당 SID의 운영상 용도를 확인하지 않고 권한을 제거하지 않았다.
   토큰 암호화·전용 서비스 계정 ACL·백업 정책은 별도 운영 조치가 필요하다.
6. 공통 서비스 계정 OAuth를 개별 사용자 로그인으로 취급할 수 없다.
   사용자 식별과 작업 소유권의 신뢰 가능한 원천이 없어 임의 인증 체계를
   추가하지 않았다. 외부 공개 전 운영 인증 계층과 연결해 별도 보완해야 한다.
7. 이전에 저장된 토큰에 만료 시각이 없으면 만료 시각을 추측하지 않는다.
   기존 SDK 호환 경로로 서버 응답에 따라 처리하고 다음 정상 저장부터 기록한다.

인증 DB 실제 토큰 조회, ACL 변경, 환경설정 변경, 운영 서버 재시작은 하지 않았다.
