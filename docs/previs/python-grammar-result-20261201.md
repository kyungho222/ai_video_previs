# Python 공백 제한 생성 문법 적용·검증 · 2026-12-01

## 판정

Python이 기존 JSON Schema를 EBNF로 변환하여 `structured_outputs.grammar`로 전달하는 기능을 적용했다. 동일 실패 원문의 새 프리비즈 작업에서 JSON 생성·객체 참조 검증·Python 실행·Blender 씬 구성·필수 실행 검증·MP4 저장이 정상 완료됐다. 모델 서버 설정은 변경하지 않았다.

사용자 의도의 전부를 충족했다는 판정은 아니다. 프레임을 직접 검토하니 손 부속 객체가 별도 사람 프록시로 변환되는 기존 문제와 인물 가림이 확인됐다. 이 문제는 출력 문법 오류와 구분하며 이번 범위에서 객체 의미를 임의 변경하지 않았다.

## 변경 경로

- `ai_video/model_gateway/schema_grammar.py`: 표준 라이브러리 기반 JSON Schema→EBNF 변환기. 새로운 xgrammar 네이티브 의존성은 없다. LRU 캐시와 원본 스키마 해시를 사용한다.
- `protocol.py`: 서버 소유 모델 매핑의 단계별 정책에 따라 grammar를 선택한다. JSON Schema 제약과 grammar 제약을 동시에 보내지 않는다. 모델이 필드 구조를 알 수 있도록 기존 스키마에서 짧은 필드·타입 표기만 생성한다. 기존 시스템 프롬프트를 누적 확장하지 않는다.
- `routing.py`, `ai_trace.py`: 기존 공통 HTTP·진단 경로를 사용한다. 요청에 적용된 문법, 응답 원문, 원본 스키마, 해시, 후검증 대상 조건을 추적한다. 문법 변환 불가 오류는 HTTP 재시도나 GPT fallback을 유발하지 않는다.
- `shared/model_client.py`: 원본 JSON을 기존 `contract_issues`로 검사하고 위반 내역을 기록한다. 기존 Python 정규화·참조·실행 검증도 유지한다.
- `model_mapping.json`: Gemma의 `previs_semantic_design`, `scene_adapter_completion`에만 문법 방식을 활성화했다. 변환기는 모델명·객체명·테스트 문구에 의존하지 않는다. 다른 공급사도 정책으로 사용할 수 있다. 사용자용 `shortform_scenario` 호출은 기존 방식을 유지한다.

## 문법의 책임과 경계

객체·배열·필수/선택 필드·타입·enum/const·null·비재귀 로컬 참조와 배열 항목 수 범위를 지원한다. 필드별 생성 순서를 정하고 중복 키·알 수 없는 필드를 허용하지 않는다. 외부 참조, 재귀 스키마, 열린 객체 키, 미지원 키워드는 명시적인 SchemaGrammarError로 거절한다. 조건을 삭제하고 전송하지 않는다.

JSON 구조 사이 공백은 개별 경계마다 ASCII 공백 최대 1개다. 빈 배열의 인접 경계처럼 두 경계가 만나는 곳에서는 최대 2개가 될 수 있으나 무제한 반복은 불가능하다. 탭·줄바꿈은 구조 공백으로 허용하지 않는다. 문자열 내부의 한국어·띄어쓰기·이스케이프는 보존한다.

수치의 최소·최대, 문자열 길이 조건은 문법의 숫자 어휘와 구분하여 Python 스키마 검증 대상으로 기록하고 검사한다. 문법 일치만으로 연출의 정확성이나 객체 참조를 정상 판정하지 않는다. 문자열 내부의 반복 등은 기존 GenerationGuard가 계속 감지한다.

## 실제 API 및 실행 검증

### 작은 문법

단일 요청 1회, HTTP 200, finish_reason=stop. 두 캐릭터의 ID와 한국어 label을 완성 JSON으로 반환했다. 구조 공백 최대 0자. 입력 71 / 출력 23 / 합계 **94토큰**, **0.90초**.

### 이전 실패와 같은 원문, 새 최초 생성

- 작업: `edcf4780-0452-4205-81a1-97dc50f560e7`
- 프로젝트: `e306aedd-7315-4ab7-9549-453fb77cef43`
- 전체 의미 설계: **1회**, 부분 보완 **0회**, 전체 재설계 **0회**
- 모델: `google/gemma-4-26B-A4B-it`
- 입력 **2910**, 출력 **2805**, 합계 **5715토큰**
- 모델 응답: **88.968초**, finish_reason=stop, 완성 JSON 8519자
- 구조 공백 최대 **1자**, 중복 키 **0건**
- 객체 5개, 구간 4개, 요구사항 3개. 원본 스키마 검사 위반 **0건**, 객체 참조 검사 통과
- 실제 Blender 씬 구성 완료, 현재 필수 실행 검사 passed=true, intentCoverage=not_certified
- 총 처리 **209.40초** / **3분 29.4초**
- 정상 complete 이벤트 및 MP4 보관 완료. 검증을 해제하여 강제 렌더링한 결과가 아니다.
- MP4: `ai_video/runtime/archive/edcf4780-0452-4205-81a1-97dc50f560e7-0.mp4`
- ffprobe: **H.264 / 640×360 / 10.000초 / 257125바이트**

진단 JSON은 runtime/diagnostics/grammar-probe-20261201.json, grammar-fresh-result-20261201.json이다. 원본 22d0fb11 및 ca7cd7d6 작업은 변경하지 않았다. 이번 검증은 기존 보관 설계 자동 복구가 아니라 동일 요청의 최초 생성 경로 검증이다.

추가 실제 생성 HTTP는 작은 검증 1회 + 전체 설계 1회로 **2회**, 합계 **5809토큰**이다. vLLM 설정 변경, GPT 개입, 사용량 DB 쓰기, 로컬 웹 서버 재시작은 하지 않았다. 로컬 archive/History에는 검증 결과가 저장됐다.

## 기존 방식과 비교

기존 json_schema 방식은 같은 원문에서 공백 128자를 감지하여 미완성으로 중단됐고 MP4를 만들지 못했다. 중단 시 공급사의 최종 usage가 수신되지 않아 전체 토큰 비용 절감률은 계산할 수 없다. 새 방식은 호출을 추가하지 않고 같은 원문을 1회에 완성했다. 문법에서 구조를 강제하면서 모델에도 필드 구조를 알려야 하므로 입력 토큰이 추가된다. 무조건 토큰 사용량이 줄었다고 보고하지 않는다. max_output_tokens=6000을 유지했다.

## 세부 연출의 한계

정상 완료 메시지에도 품질 경고 1건과 의미 일치 확인 불가 안내가 있다. 카메라 진단에는 woman_01의 2.5~3.75초 action_off_camera가 남았다.

샘플 프레임 검토에서 `hands_01`의 `kind=part_of_person`이 실행 설계에서 `human`으로 변환돼 추가 사람 프록시처럼 보이는 문제를 확인했다. 원본 AI JSON과 실행 데이터 간 객체 유형 정규화 문제이며 공백 반복과 별개다. 배경/노을/손 참조의 실제 시각적 표현, 오버더숄더 및 손 클로즈업 등 모든 사용자 요구사항의 충족을 이번 문법 검증만으로 인증하지 않는다.

## 적용 시점

코드는 저장소에 반영되어 있고 별도 검증 프로세스에서 실행했다. 실행 중인 로컬 서버에는 재시작 후 반영된다. 서버 측 모델 매핑 캐시도 프로세스 재시작으로 갱신된다. 이번 작업에서 운영 배포나 Git commit/push는 하지 않았다.

## 회귀 결과

- 관련 검증: **169 통과, 기존 정책 충돌 테스트 1개 제외**.
- 전체 suite: **1210 통과, 4 실패, 1 건너뜀**, 167.62초. 이전부터 남아 있던 동일한 4개 테스트 실패이며 전체 통과라고 보고하지 않는다.
  - assets/test_workflow_mapping_improvements.py::test_missing_background_is_identified_for_repair
  - integration/test_pipeline_entry_to_submit.py::test_api_scenario_previs_saved_preparation_to_real_wan_payload
  - previs/test_semantic_compilation.py::test_direct_card_edit_preserves_original_plan_and_uses_effective_action
  - video/test_token_optimization.py::TokenOptimizationTests::test_shared_rules_are_compact_and_user_words_remain
- 새 검증은 실제 생성 문법을 작은 스키마에서 해석하여 기존 정상 JSON·한국어·이스케이프·문자열 내부 공백·필수/선택 필드·null/enum·배열 경계를 확인한다. 알 수 없는 키워드/외부 참조/열린 객체/잘못된 required 및 전송 전 실패 시 무호출도 검증한다. 실제 서버의 grammar compilation과 전체 실행은 위 실제 API 검증으로 확인했다.
