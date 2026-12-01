# AI 요청 및 반환 구조 개선 (2026-11-30)

## 적용 범위
- 장면 설계 지침을 필수 계약/보안/상태/카메라 규칙과 선택 상세 지침(소품 상호작용, 제스처, 공간 경로)으로 구분했다. 실제 요청과 기존 설계에 필요한 상세 지침만 보낸다. JSON schema와 안전 필터는 유지한다.
- 사전 분석 원문은 pythonPromptHints에 보존한다. AI 입력에는 동일 근거 문장을 한 번만 넣고 분류별 인덱스로 연결한다. unverified_source_candidates로 표시하여 사용자 요청보다 우선하지 않게 한다. 부정 소품·영문 부분 문자열 오인식을 줄이고 사운드와 최초 상태 근거를 추가했다.
- 명시적인 units.size / sizeUnit / sizeMode=dimensions를 실행 크기로 변환한다. 기존 단위 없는 배율은 변경하지 않는다. 사람은 선언된 높이를 1.94m 기준의 균등 배율로 변환한다. 값의 크기만으로 단위를 추측하지 않는다.
- 기존 참조 복구, 소유 방향/자기 참조 정규화 및 순환 관계 검사를 재사용한다. 명시된 카탈로그 소품 수량의 부족분을 기존 생성/배치 경로에서 보완한다. 불명확한 소유자나 알 수 없는 객체를 임의로 만들지 않는다.
- 발언/제스처만 있는 구간의 잘못된 루트 좌표를 직전 이동·자세 상태로 보정한다. 기존의 명시적 이동과 순차 동작 종료 위치는 보존한다. 사용자 원문으로 확인된 실제 장소·시간 전환에는 위치 재설정을 허용하며 단순 카메라 구간 변경에는 허용하지 않는다.
- 기존 최초 착석/소지 상태와 후속 상태 상속 경로를 재사용한다. 시작 이미지 한 장 전달 정책은 변경하지 않는다.
- 원문에서 인용된 대사와 화자 표기·순서·동시 발언을 기록하고 분량을 추정한다. 시간 충돌은 경고로만 남기며 대사/영상 길이를 자동 변경하지 않는다. 노래는 말하기 속도로 확정 판정하지 않고 템포 확인 필요로 구분한다. 추가 AI 호출은 없다.

## 측정 및 한계
패널 대화 예시의 시스템 지침 13,847자 → 6,981자(49.6% 감소). 실제 토큰 수나 공급사 영상 품질을 측정한 결과는 아니다. planningPrompt에 선택 지침과 문자 수를 기록하고 dialogueTiming에 대사 분석을 기록한다.

AI 반환 형식을 전면 교체하지 않았다. 기존 숫자 필드는 호환성을 위해 유지하며 Python이 기존 어댑터에서 실행 수치와 보정을 담당한다. 의미가 불명확한 필수 관계/발언 주체는 추측하여 확정하지 않는다. 대사 속도는 추정치이며 실제 음성 청취 검증을 대체하지 않는다.

## 검증
전용 회귀 테스트는 단위/배율, 소품 수량, 제스처 루트 유지, 실제 장면 전환, 순차 동작 상속, 대사 원문/동시 발언, 1회 설계 호출 및 JSON 계약 유지를 검사한다. 관련 전체 회귀 검사에서 기존 두 실패(영상 공통 지침의 3,000자 기대값, missingAssets의 추가 필드 기대값)가 남아 있다. 이번 변경으로 추가된 실패는 없다. 실제 신규 영상 생성/외부 표본 전송은 실행하지 않았다.

## 수정 파일
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_pipeline.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/object_union.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/contracts/canonical_scene.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/video/prompts/character_direction.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/contracts/requirement_ledger.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/previs/test_pipeline_continuity.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/previs/test_ai_request_contract.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_state.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/common_scene_adapter.py`
