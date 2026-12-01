# 인증 안정화·모듈 분리 검증 (2026-12-01)

## 적용

기존 인증 관리자·공개 API·SQLite 자격증명·콜백 계약을 유지했다.
SDK OAuth 조정만 `jutsu_auth/oauth_provider.py`로 분리하고 MCP 소유자와 책임을 나눴다.
모듈별 역할·조회 API·복구 원칙은 [인증 구조](../architecture/jutsu-authentication.md)를 참조한다.

## 검증 범위

최종 인증·작업 재개·아키텍처 회귀: **58 passed** (12.08초).
실행 명령:

```powershell
python -B -m pytest tests/test_auth_stabilization.py tests/test_jutsu_reauthentication.py tests/test_jutsu_module_boundaries.py tests/previs/test_remote_execution_checkpoint.py tests/previs/test_remote_scene_execution.py tests/architecture -q -p no:cacheprovider --basetemp=ai_video/runtime/auth-complete-20261201
```

- 기존 인증·재인증, 공개 호환성, 체크포인트, 원격 작업 재개, 아키텍처 검증.
- 설치된 실제 MCP OAuth SDK + 실제 SQLite + 모의 HTTP 응답으로 토큰 만료/갱신,
  refresh token 회전 및 미회전, 갱신 거절 뒤 승인 코드 교환, 네트워크/503 장애 후 재시도.
- 독립 클라이언트의 동시 만료 토큰 갱신 1회, 두 관리자 간 브라우저 실행 1회.
- 별도 OS 프로세스의 파일 잠금 경합 및 강제 종료 후 잠금 해제.
- 응답이 불확실한 원격 변경은 동일 operationId 조회로 전환하며 원래 변경 재전송 0회.
- 거절 콜백·SDK 예외 로그의 민감정보 비출력, snapshot/probe/busy 응답 구분.

## 실제 Higgsfield 연결

로컬 서버를 재시작했고 저장 토큰 재사용, MCP 도구 탐색과 명시적 ping 성공을 확인했다.
별도 테스트 클라이언트에서도 실제 연결 → 로컬 세션 종료 → 새 연결 → ping을 확인했다.
초기 연결 4.807초, 재연결 2.858초, 선택 도구 13개, 두 번 모두 connected/passed였다.
테스트 중 AI 호출·프로젝트 생성·원격 변경은 0회다.
결과 파일: `ai_video/runtime/auth-live-reconnect-20261201.json`.

원격 세션 종료 요청에서는 `Session termination failed: 500`이 두 번 발생했다.
따라서 이 결과는 새 transport 연결 및 ping 성공을 증명하며, 원격 세션이 정상 폐기됐거나
서버가 강제 만료한 세션에서 복구됐다는 증명은 아니다.

실제 Higgsfield 토큰을 강제 만료/폐기하거나 사용자 네트워크를 차단하지 않았다.
브라우저 실제 재승인 및 영상 생성 중 인증 장애 후 원격 작업 재개는 실서비스에서 미검증이다.
모의 응답으로 검증한 경로와 실제 공급자 복구 성공을 구분한다.

## 전체 회귀 실행에서 남은 실패

중간 전체 실행: **1171 passed, 12 failed, 1 skipped** (148.03초).
이 실행 이후 추가한 인증 사례는 별도의 최종 인증 회귀 명령으로 검증한다.
실패를 정상으로 처리하거나 인증 변경 범위에서 무관한 기능을 수정하지 않았다.
원문 로그: `ai_video/runtime/auth-full-20261201.log`.

실패한 테스트:

1. `tests/assets/test_guide_image_priority.py::test_proxy_appearance_never_becomes_final_image_appearance`
2. `tests/assets/test_guide_image_priority.py::test_endpoint_quality_failure_keeps_generated_image_and_continues[results0-1-verified-first_frame]`
3. `tests/assets/test_guide_image_priority.py::test_endpoint_quality_failure_keeps_generated_image_and_continues[results1-1-invalid-first_last]`
4. `tests/assets/test_guide_image_priority.py::test_endpoint_quality_failure_keeps_generated_image_and_continues[results2-1-invalid-first_frame]`
5. `tests/assets/test_guide_image_priority.py::test_endpoint_quality_failure_keeps_generated_image_and_continues[results2-1-invalid-first_last]`
6. `tests/assets/test_guide_image_priority.py::test_natural_hands_policy_does_not_enforce_a_pocket_ban`
7. `tests/assets/test_workflow_mapping_improvements.py::test_missing_background_is_identified_for_repair`
8. `tests/integration/test_pipeline_entry_to_submit.py::test_api_scenario_previs_saved_preparation_to_real_wan_payload`
9. `tests/previs/test_semantic_compilation.py::test_direct_card_edit_preserves_original_plan_and_uses_effective_action`
10. `tests/shared/test_structured_output_stability.py::test_stability_profile_keeps_scenario_wire_unchanged`
11. `tests/shared/test_structured_output_stability.py::test_stream_abort_preserves_partial_and_does_not_retry`
12. `tests/video/test_token_optimization.py::TokenOptimizationTests::test_shared_rules_are_compact_and_user_words_remain`

확인된 실패 위치는 에셋/가이드 정책, 시나리오 모듈의 제거된 심볼을 참조하는 통합 테스트,
편집 시나리오의 AI 호출 여부, 모델 설정/응답 안정화, 프롬프트 길이 검증이다.
깨끗한 기준 브랜치와 비교한 결과는 아니므로 모두 기존 실패였다고 단정하지 않는다.
