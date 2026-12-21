# 공용 AI 모델 게이트웨이

시나리오 생성, 프리비즈 설계, 입력 검사 및 영상 검수에서 사용하는 채팅 모델을 연결합니다. 호출자가 보낸 모델 별칭이나 API 모델 ID를 [model_mapping.json](model_mapping.json)에서 찾아 공급사, 모델 ID, API 주소와 인증 방식을 결정합니다. 영상 생성과 이미지 생성의 모델·인증 설정은 각 생성 어댑터에서 관리합니다.

## 모델 선택 및 재시도

| 단계 | 기본 동작 |
| --- | --- |
| 모델 ID 해석 | 누락되거나 비활성화됐거나 매핑에 없는 ID는 `gpt-6-luna`로 해석합니다. |
| 일반 채팅 요청 | 호출부가 fallback을 허용하면 선택 모델을 최대 한 번 재시도하고, 계속 실패하면 대체 모델에 한 번 요청합니다. 게이트웨이 기본 대체 모델은 `gpt-6-luna`입니다. |
| 시나리오 생성 | 발화 의도 분석, 생성 및 관련 보정의 대체 모델은 Gemma 4입니다. |
| 프리비즈 설계 | 콘솔 기본 채팅 모델은 Gemma 4입니다. 일반 Gemma 최초 설계는 읽기 제한 90초에 걸리면 같은 모델 재시도 없이 대체 모델로 전환합니다. Gemma JSON 모드에서 `PREVIS_GEMMA_ONLY=1`로 실행하면 설계용 fallback을 끄고 최초 설계 읽기 제한을 180초로 적용합니다. |
| 입력 검사와 일부 프리비즈 보정 | 입력 검사는 Gemma 4를 사용하며, 실행 전 검수와 실행 보정 등 지정된 프리비즈 단계도 게이트웨이 fallback을 끕니다. |

콘텐츠 정책에 따른 거절 응답은 다른 모델로 재요청하지 않습니다. OpenAI 인증이 HTTP 401로 거부되면 별도 인증을 쓰는 대체 모델이 허용된 경우에만 해당 모델로 전환합니다. 이미 대체 모델로 지정된 모델을 호출하는 경우 게이트웨이 내부에서는 모델 전환 없이 결과를 반환합니다.

위 재시도 횟수는 게이트웨이 호출 단위입니다. [서비스 모델 클라이언트](../video_higgsfield_jutsu/python_backend/integrations/model_client.py)도 일시적인 HTTP 오류와 통신 오류를 별도로 재시도할 수 있습니다. 대체 모델까지 도달한 요청은 이후 재시도에서도 같은 대체 모델을 사용합니다.

## 요청·응답 및 모델 목록

- OpenAI 채팅 요청은 `/responses`를 사용합니다.
- 다른 공급사는 `/chat/completions`용으로 메시지, 이미지, 함수 호출과 도구 결과를 변환합니다. 응답과 토큰 집계는 기존 호출부가 사용하는 Responses 형식으로 정규화합니다.
- Gemma의 일반 구조화 응답과 DeepSeek·Moonshot 계열의 JSON 객체 요청에는 출력 필드 지침을 전달합니다. Gemma 프리비즈 요청에 씬 카드별 비트 그룹이 있으면 해당 그룹을 유지하는 JSON 스키마도 전송합니다.
- `GET /api/chat/models`는 `models`, `default`, `directBlenderModel`, `options`를 반환합니다. `options`는 API 모델 ID로 중복을 제거한 뒤 각 모델의 `value`, `label`, `provider`, `configured`를 제공합니다. `configured`는 서버 설정으로 요청 경로를 해석할 수 있는지 나타내며, 실제 연결 성공 여부는 별도 확인이 필요합니다.
- 기존 OpenAI `/moderations` 요청을 받는 경로는 별도로 유지됩니다. 이 경로는 전송 오류와 일부 일시적인 HTTP 오류만 재시도하며 채팅 모델 fallback을 적용하지 않습니다.

## 서버 환경 설정

| 공급사·인증 방식 | 인증 키 환경 변수 | API 주소 재정의 |
| --- | --- | --- |
| OpenAI | `OPENAI_API_KEY` 또는 서버의 OpenAI 계정 라우팅 | `OPENAI_API_BASE_URL` 또는 `OPENAI_BASE_URL` |
| Anthropic | `ANTHROPIC_API_KEY` | `ANTHROPIC_API_BASE_URL` |
| Google Gemini | `GOOGLE_API_KEY` 또는 `GEMINI_API_KEY` | `GOOGLE_API_BASE_URL` |
| Gemma 4 | `LOCAL_API_KEY` | `GEMMA_API_BASE_URL` |
| DeepSeek | `DEEPSEEK_API_KEY` | `DEEPSEEK_API_BASE_URL` |
| Qwen | `ALIBABA_API_KEY`, `DASHSCOPE_API_KEY`, `QWEN_API_KEY` 순서 | `QWEN_API_BASE_URL` |
| 사내 Qwen 3.8 | `LOCAL_API_KEY` | `QWEN_API_BASE_URL` |
| xAI | `XAI_API_KEY` | `XAI_API_BASE_URL` |
| Mistral | `MISTRAL_API_KEY` | `MISTRAL_API_BASE_URL` |
| Moonshot | `MOONSHOT_API_KEY` 또는 `KIMI_API_KEY` | `MOONSHOT_API_BASE_URL` |

별도 주소를 지정하지 않으면 모델 매핑의 `api_base`, 공급사 기본 주소 순으로 적용합니다. API 주소와 인증은 서버에서 관리하며, 프론트는 모델 식별자만 전달합니다. API 주소에는 HTTPS를 사용하며 사용자 정보, 쿼리 및 프래그먼트는 허용하지 않습니다.

게이트웨이 환경 설정은 프로젝트 루트 `.env`, `ai_video/video_higgsfield_jutsu/.env`, 프로세스 환경 순으로 읽으며 뒤의 값이 우선합니다. `api_key_name`이 `local`인 매핑은 `LOCAL_API_KEY`가 비어 있으면 `LOCAL_EMPTY`를 사용합니다. Anthropic의 워크스페이스 지정이 필요한 경우 `ANTHROPIC_WORKSPACE_ID`를 설정합니다. 매핑이나 환경을 변경한 뒤 서버를 재시작합니다.

## 파일 구성

- [model_mapping.json](model_mapping.json) — 모델 별칭, 실제 API 모델 ID, 공급사 및 모델별 요청 옵션
- [routing.py](routing.py) — 모델·인증 해석, 호출, 재시도, fallback 및 진단 로그
- [protocol.py](protocol.py) — 요청 변환, 구조화 응답 및 사용량 정규화
