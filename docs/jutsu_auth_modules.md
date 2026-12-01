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
