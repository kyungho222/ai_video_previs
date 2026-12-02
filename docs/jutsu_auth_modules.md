# 인증 모듈 구성

인증 정책을 변경하지 않고 기존 구현을 역할별로 이동했다.
OAuth DB 경로·스키마, HTTP API, 시간 제한, 도구 허용 목록과
Gemma/Wan API 키 인증 분리는 유지한다.

| 모듈 | 책임 |
| --- | --- |
| `ai_video/jutsu_auth/storage.py` | 토큰·만료 시각·OAuth 클라이언트 정보·콜백 state·인증 이벤트 저장, 프로세스 간 잠금 |
| `ai_video/jutsu_auth/oauth_flow.py` | 승인 URL과 callback 대기, state 전달, 상태 변경 알림 |
| `ai_video/jutsu_auth/oauth_provider.py` | 기존 MCP OAuth SDK 연동, 토큰 복원·갱신·실패 분류 |
| `ai_video/jutsu_auth/client.py` | MCP 세션 소유, 필수 도구 조회, 호출 큐, ping·재연결 |
| `ai_video/jutsu_auth/call_wait.py` | 연결 준비 대기, 도구 응답과 재인증 대기 시간 분리, 취소 처리 |
| `ai_video/jutsu_auth/connection_state.py` | 안전한 오류 분류 및 SDK 로그 필터 |
| `ai_video/jutsu_auth/manager.py` | 백그라운드 연결 유지, 준비 상태 확인, 브라우저 승인 조율 |
| `ai_video/jutsu_auth/browser_approval.py` | 설정된 브라우저 프로필의 승인 실행 |
| `ai_video/jutsu_auth/routes.py` | 상태·연결·콜백·이벤트 HTTP API |
| `ai_video/jutsu_auth/__init__.py` | 공개 import 및 클라이언트 팩터리 |
| `ai_video/jutsu_auth/jutsu_auth.py` | 기존 import 호환용 export만 유지 |

저장소·콜백·시간 대기 모듈은 애플리케이션 또는 MCP 클라이언트 모듈을
역으로 import하지 않는다. 콜백은 상태 변경 함수를 주입받고,
시간 대기는 시작 함수 및 상태 dict를 주입받는다.

## 기존 import 호환

```python
from ai_video.jutsu_auth import JutsuPythonClient, OAuthStorage
from ai_video.jutsu_auth.jutsu_auth import JutsuPythonClient, OAuthStorage
```

두 경로는 각각 `client.JutsuPythonClient`, `storage.OAuthStorage`와 동일한
클래스다. 기존 `_redirect`, `_callback`, `_wait_connected`, `_wait_call_result`
진입점도 남겨 위임한다. `_authorization_url`은 하나의 OAuthFlow 상태를 읽고
쓰는 property이며, URL을 별도 복사본으로 중복 관리하지 않는다.

## 검증

모듈 경계 테스트는 분리 전 4개 실패·4개 통과, 분리 후 모두 통과했다.
인증·SDK·프로세스 잠금·API 오류·프리비즈 회귀 테스트 합계
**94 passed in 3.82s**. 결과는 `ai_video/runtime/auth-module-refactor-tests.txt`.

```powershell
C:/Python314/python.exe -B -m pytest tests/test_jutsu_module_boundaries.py tests/test_auth_current_pipeline.py tests/test_jutsu_reauthentication.py tests/test_auth_stabilization.py tests/shared/test_model_error_logging.py tests/test_scene_diagnostics_artifact_local.py tests/test_scene_diagnostics_chunks_local.py tests/test_previs_duration_local.py -q -p no:cacheprovider
```

실제 외부 인증·영상 생성·DB 마이그레이션·서버 재시작은 수행하지 않았다.
앞선 안정성 검토에서 확인한 사용자별 접근 권한 및 서버 재시작 후 전체 작업
복원에 관한 한계는 이 구조 분리 작업의 변경 대상이 아니다.

## 2026-12-02: 전송 태스크 종료 시 요청 대기 누락 보정

제보 로그: 작업 `1bf00bcb`가 `network_error` / `ExceptionGroup` 이후 혼합된 재인증·도구 대기 초과 메시지로 실패하고, 이후 연결 상태가 connected로 복구됐다. 436.44초는 설계와 Python 실행 전체 구간이며 단일 인증 대기 시간으로 단정할 수 없다. 제보만으로 DNS, TLS, 네트워크 타임아웃 등 하위 원인을 확정할 수 없다. 연결 복구는 실패한 작업의 완료를 뜻하지 않는다.

외부 요청 없이 AnyIO 전송 태스크 그룹의 ConnectError를 재현했다. 연결 소유자가 취소로 call_tool을 빠져나온 뒤 ExceptionGroup을 처리할 때, 큐에서 이미 꺼낸 활성 Future를 완료하지 않아 별도 응답 예산이 만료될 때까지 남는 결함을 확인했다(수정 전 테스트 실패).

`client.py`가 소유자 범위에서 활성 Future를 보존하고, 연결 종료 시 활성 요청과 미전송 큐에 구조화된 ConnectionFailure를 전달한다. 기존 remote_tools 복구 정책을 사용하므로 조회만 안전하게 재시도하고, 원격 작업 ID 없는 변경 명령은 자동 재전송하지 않는다. 연결 이벤트에는 실제 세션 시작 이후 경과 시간을 기록하고, 오류 로그에는 분류와 활성 도구 이름만 추가한다. 예외 원문·인증정보는 출력하지 않는다. `call_wait.py`는 재인증 예산과 도구 응답 예산의 초과 메시지를 구분한다.

로컬 인증 회귀: `tests/test_auth_transport_loss_local.py` 및 기존 인증 4개 테스트 파일. 연결 단절 전파, 명시적 종료, 예산별 메시지, 비밀정보 비노출, 중복 변경 명령 방지와 기존 재인증 경로를 검증했다. 실제 외부 Higgsfield 단절/복구, 원격 작업 재개와 서버 재시작은 실행하지 않았다.

## 2026-12-02: 로컬 연결 버튼 정체와 구형 이벤트 DB 이관

실제 로컬 127.0.0.1:9000에서 status는 connecting에 머물고 events는 HTTP 500을 반환했다. 읽기 전용 스키마 확인 결과 기존 auth_events는 id/event/started/completed/duration/success/reason 7열, 현재 저장 모듈은 id/completed/value 3열이었다. CREATE TABLE IF NOT EXISTS만으로는 기존 테이블이 변경되지 않아 3값 INSERT와 value 조회가 실패했다. 실패 처리 중 감사 이벤트 저장도 실패하여 상태/ready 신호 갱신까지 도달하지 못하는 경로를 테스트에서 재현했다.

수정은 기존 ai_video/jutsu_auth 모듈 구조를 유지했다. storage.py 생성 시 BEGIN IMMEDIATE로 워커 간 이관을 직렬화하고, 알려진 구형 이벤트 테이블을 auth_events_legacy_<랜덤ID>로 보존한 뒤 현재 형식으로 복사한다. credentials/pending/토큰 값은 변경하지 않는다. 재초기화는 중복 이관하지 않는다. client.py는 연결 실패를 기록하다 감사 저장이 다시 실패해도 예외 원문 대신 유형만 기록하고 disconnected/ready 처리를 완료한다.

프론트 previs-console.js의 오래된 connected 스냅샷이 클릭을 상태 조회만으로 종료시키던 경로도 재현·수정했다. 실제 연결 요청을 백엔드에 전달하며 유효 인증은 백엔드가 재사용한다. 두 콘솔 HTML의 모듈 버전을 갱신했다. 운영 화면에서 숨긴 연결 요소의 표시 정책과 인증 라우터는 바꾸지 않았다. 내부 IP의 기존 API 주소 선택 문제도 코드에서 확인했지만 이번 실제 원인은 구형 DB였으므로 라우팅 변경으로 범위를 확대하지 않았다.

실제 로컬 DB를 현행 storage 생성자로 이관했다. 기존 감사 기록 55건과 구형 테이블을 보존했으며, 이관 직전/직후 credentials의 메모리 내 해시 비교가 동일함을 확인했다(토큰·해시는 출력하지 않음). 서버 재시작이나 토큰 삭제 없이 기존 백엔드 점검이 재연결하여 status HTTP 200 / connected / 도구 13개, events HTTP 200을 확인했다.

테스트는 tests/test_auth_event_migration_local.py, tests/test_console_auth_button_local.py 및 기존 인증 회귀를 사용했다. 모의 브라우저는 외부 OAuth 사이트나 생성 API에 접근하지 않았다. node --check와 git diff --check도 통과했다. 확장 UI 회귀에서는 과거 system 탭 선택자와 320px 운영 화면 높이 검사 2개가 실패했으므로 전체 프론트 회귀 통과로 표현하지 않는다. 이 두 UI 영역의 기능/스타일은 이번 수정에서 변경하지 않았다.

최종 인증·연결 버튼 관련 회귀: **58개 통과(11.17초)**. 실제 로컬 연결은 connected/도구 13개, 이벤트 조회 HTTP 200으로 확인했다.
