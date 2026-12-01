# JSON Schema 출력 안정화 검토 · 2026-12-01

## 현재 판정

클라이언트 안정화 및 부분 보완 간소화는 적용했다. 정상 경로의 최종 MP4 생성 완료는 달성하지 못했다. GPU 서버 설정 확인이 필요하며, 기존 보관 설계의 카메라 의미·측정 조건도 미해결이다. 실행 중인 로컬 웹 서버는 재시작하지 않았다. 시나리오 생성용 프롬프트·반환 규격·AI 호출 정책은 변경하지 않았다.

## 검증된 원인과 확인 불가능한 범위

- 설정된 Gemma 서버의 `/version`: vLLM **0.24.0**. `/openapi.json`은 `json_schema`, `strict`, `structured_outputs`를 제공한다.
- 의도적으로 사용자 문구와 다른 enum을 강제한 요청이 `SCHEMA_ENFORCED`를 반환했다. JSON Schema 제약이 실제 생성에 영향을 주는 것을 확인했다.
- 동일한 보관 부분 보완 요청을 스트리밍으로 보내자 JSON 토큰 사이의 공백이 512자 연속 발생했다. 진단 클라이언트에서 연결을 닫았다. 완성 JSON이 아니었다.
- `structured_outputs={disable_any_whitespace:true}`만 보내면 400이다. 같은 객체에 JSON 제약도 전달해야 API 검증을 통과한다.
- JSON 제약과 공백 옵션을 함께 전달하면 HTTP 200이지만, 복잡한 의미 설계에서 공백 반복이 재발했다. HTTP 수락은 옵션의 엔진 적용을 보장하지 않는다.
- vLLM 0.24.0의 xgrammar/guidance 구현은 `vllm_config.structured_outputs_config.disable_any_whitespace`를 읽어 grammar compiler를 구성한다. 요청 객체의 동명 옵션만으로 서버 설정을 바꾸지 못한다.
- 실제 GPU 프로세스의 시작 명령과 선택된 backend는 이 서비스 API에 노출되지 않는다. `/server_info`는 404였다. 현재 backend가 xgrammar인지 guidance인지는 확정하지 않았다.
- 기존 JSON object 방식도 동일 복잡한 요청에서 공백 반복으로 중단됐다. 검증되지 않은 대체 방식을 자동 활성화하지 않았다.

확인한 버전의 공식 구현:
- https://github.com/vllm-project/vllm/blob/v0.24.0/vllm/entrypoints/openai/chat_completion/protocol.py
- https://github.com/vllm-project/vllm/blob/v0.24.0/vllm/v1/structured_output/backend_xgrammar.py
- https://github.com/vllm-project/vllm/blob/v0.24.0/vllm/v1/structured_output/backend_guidance.py

## 적용 코드

1. 기존 model gateway에 역할별 structured_output 모듈을 추가했다. 별도 장면 어댑터는 만들지 않았다.
2. 모델 매핑의 단계별 정책으로 `previs_semantic_design`, `scene_adapter_completion`만 guarded SSE를 사용한다. 사용자용 `shortform_scenario`는 기존 비스트리밍 요청을 유지한다.
3. 문자열 내부 공백과 이스케이프를 구분하여 **JSON 구조 사이 128자 연속 공백**을 감지한다. 512자 이상 지속되는 짧은 패턴 반복도 감지한다. 중단 시 HTTP 스트림을 닫는다.
4. 원본 모델 텍스트를 유지하며 finishReason, abortReason, maxStructuralWhitespace, usageComplete를 저장한다. 미완성 JSON·잘못된 JSON·불확실한 중복 키·안전하게 복원한 중복 키를 구분한다. 부분 보완의 스키마 위반은 별도 fieldIssues로 보존한다.
5. 생성 결과가 도착한 guarded 요청은 HTTP 계층의 무조건 재시도/GPT fallback으로 보내지 않는다. 기존 도메인 복구 예산만 사용할 수 있다. 보완 호출은 기존 공통 1회 한도를 유지한다.
6. 중단 응답의 누락 토큰 수를 0 또는 임의 추정값으로 채우지 않는다. 공급사 최종 usage를 받지 못했음을 표시한다.
7. 부분 보완은 이미 알고 있는 요구사항 ID, 씬 범위, 원문, stage, priority를 AI가 다시 출력하지 않게 했다. Python이 기존 값을 복원하고 AI는 누락 selector와 대상 subset만 반환한다. 원본 객체·동작·카메라 설계는 변경하지 않는다. 기존 스키마/참조 검사를 유지한다.
8. max_output_tokens는 부분 보완 **1200**, 전체 의미 설계 **6000**으로 유지했다. 기존 시스템 프롬프트에 긴 보정 지침을 덧붙이지 않았다.
9. 확인 결과 효과가 없었던 요청 단위 공백 옵션은 Gemma 운영 프로필에서 제거했다. 프로필에 서버 설정 필요 상태를 남겼다. 다른 검증된 공급사 설정에서 사용하는 명시적 옵션 전달 기능과 단위 검증은 유지한다.

## 실제 비교

| 검증 | 결과 | 공급사 usage | 시간 |
| --- | --- | --- | --- |
| 이전 보완 | length, 불완전 JSON | 입력 1150 / 출력 1200 / 합계 2350 | 17.11초 |
| 단순 schema | stop, 완성 JSON | 입력 18 / 출력 10 / 합계 28 | 0.16초 |
| 이전 보완 요청 재현 | 512 공백에서 진단 중단 | 최종 usage 미수신 | 6.69초 |
| 공백 옵션 단독 | HTTP 400, 생성 전 거절 | 없음 | 0.14초 |
| 옵션+제약, 기존 보완 규격 | stop, 완성 JSON이나 미확정 답변 | 입력 980 / 출력 23 / 합계 1003 | 0.30초 |
| 간소화 보완+실행 재현 | stop, 완성 JSON / Blender 실행 완료 / 카메라 검증 실패 | 입력 577 / 출력 295 / 합계 872 | 보완 2.532초 / 작업 49.53초 |
| 동일 원문 최초 전체 설계 | 128 구조 공백에서 중단 | 최종 usage 미수신 | 작업 10.83초 |
| JSON object 대체 비교 | 128 구조 공백에서 중단 | 최종 usage 미수신 | 별도 진단 파일 |
| enum 강제 검증 | stop, 사용자 문구와 다른 schema 값 반환 | 입력 23 / 출력 18 / 합계 41 | 별도 진단 파일 |

이번 검증 HTTP 요청은 총 **8회**이다. **1회는 400으로 생성 전 거절**, 나머지 7회 중 **4회가 종료 usage를 반환**, **3회는 공백 감지로 스트림을 닫아 최종 usage 미수신**이다. 확인된 토큰 합계는 **1944**이고 미수신 3회의 사용량은 합산하지 못했다. 따라서 1944를 전체 과금 토큰이라고 보고하지 않는다. 사용량 DB에는 기록하지 않았다.

동일 실패 설계 재사용 작업 `54098839-10d2-4d93-8c6e-c6b56be641a7`에서는 추가 AI 1회만 사용했다. 전체 장면 재설계는 0회이며 객체 6개 및 관계 참조를 유지하여 실제 Blender 실행을 완료했다. 다만 `Pan-in`, `medium shot`, `close-up`, `over-the-shoulder shot` 등의 보완 결과가 현재 실행 검사 selector와 맞지 않거나 기존 카메라에 근거가 없어 필수 카메라 검증에서 실패했다. 이를 검증 해제나 의미가 다른 카메라로 치환하지 않았다.

별도 최초 생성 검증 `be08de32-482b-47dc-b2db-c5a0953b6bad`는 의미 설계 1회 도중 공백을 감지하여 중단했다. 추가 재시도 및 전체 재설계는 0회다. 이 작업은 기존 실패 설계의 자동 복구 성공으로 세지 않는다.

## GPU 서버에서 확인할 항목

실제 vLLM container의 시작 명령, backend, structured_outputs_config를 먼저 확인한다. xgrammar를 사용하는 경우 0.24.0의 시작 옵션 형태는 다음과 같다. 이 저장소의 영상 서비스 컨테이너가 아닌 **Gemma GPU 서버의 vLLM 시작 명령**에 해당한다.

```bash
--structured-outputs-config '{"backend":"xgrammar","disable_any_whitespace":true}'
```

현재 GPU 서버의 실행 설정을 확보하기 전에는 이 옵션을 실제 적용했다고 보고할 수 없다. 서버 설정 후 단순 enum → 보관된 보완 요청 → 현재 전체 의미 스키마를 재검증하고 실제 정상 MP4 완료 여부를 확인해야 한다. 백엔드 변경 시 지원 스키마 특성도 함께 확인한다.

## 진단 자료

`ai_video/runtime/diagnostics/` 아래 structured-server, structured-matrix, structured-compact-probe, structured-enforcement-probe, structured-replay-result, structured-fresh-result, structured-alternative-probe의 20261201 JSON을 보관했다. 원본 22d0fb11 checkpoint는 수정하지 않았다. 원격 프로젝트 변경은 격리된 검증 job에서 수행했다.

최종 정상 MP4, 사용자 의도 충족, 실제 backend 시작 설정은 **미검증/미완료**다. 이전 작업의 검토용 MP4를 이번 정상 결과물로 재사용하지 않았다.

## 회귀 검증

- 새 공백·반복 감지, SSE 연결 종료, 원문 보존, 정확한 usage, JSON 오류 분류, 스키마 위반 구분, Python 소유 필드 복원 및 기존 무결성 회귀를 포함해 전체 suite를 실행했다.
- 전체 결과: **1194 통과, 4 실패, 1 건너뜀**. 실패 4개는 이전 검증과 동일한 테스트다. 전체 통과라고 보고하지 않는다.
  - assets/test_workflow_mapping_improvements.py::test_missing_background_is_identified_for_repair
  - integration/test_pipeline_entry_to_submit.py::test_api_scenario_previs_saved_preparation_to_real_wan_payload
  - previs/test_semantic_compilation.py::test_direct_card_edit_preserves_original_plan_and_uses_effective_action
  - video/test_token_optimization.py::TokenOptimizationTests::test_shared_rules_are_compact_and_user_words_remain
- `git diff --check` 통과. 별도 관련 검증은 변경 중간 시점 147 통과, 기존 충돌 테스트 1개 제외였다. 마지막 전체 suite는 이후 변경까지 포함한다.

마지막 종료 원인 표시 변경은 별도 관련 회귀로 재검증했다. 전체 suite 결과는 해당 메시지 개선 전 시점의 결과이며, 공백 제어·보완 규격·스트리밍 동작은 포함한다.
