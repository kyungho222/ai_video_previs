# AI 설계 실패 대응 및 대체 생성 (2026-11-30)

## 실제 연결한 처리 흐름
1. 사용자 원문 → sourceRequirements: AI requirements와 독립적으로 원문, 명시적 인원/카탈로그 소품 수량, 인용 대사, 행동 순서 근거, 촬영 조건, 상태 및 정확한 에셋 ID를 보관한다. 추출은 부분적이며 원문보다 우선하지 않는다.
2. 원본 AI 응답 보존 → 공통 어댑터 complete_execution_fields: 누락 색상/크기/좌표/회전/카메라 수치와 시간 가중치를 Python에서 완성한다. 기존 수치는 덮어쓰지 않는다. 정확히 참조된 기존 에셋의 타입·정의는 재사용하되 이름 유사성으로 연결하지 않는다.
3. 형식·의미·실행 규격을 분리: 누락된 주체/행동/객체 유형을 임의의 idle/prop으로 바꾸지 않는다. 의미가 없는 동작을 확정 생성한 것으로 기록하지 않는다. 단위 변환 중 다른 enum 오류가 있어도 단위 정보는 유지해 다시 정규화한다.
4. 기존 관계·배치·동작·카메라 자동 복구와 최소 표현을 재사용한다. 관계 대체 경로에서도 원문 필수 객체를 복원한다. 복원 후에도 명시적 필수 객체/최소 수량이 부족하면 core 미해결로 남긴다. 단순 파일 생성으로 사용자 의도 충족을 인증하지 않는다.
5. 지원하지 않는 세부 동작의 최소 표현은 original action/actor/target/beat/서버 배정 시간/원래 의도를 deferredExpressions로 기록한다. executionConfirmed=false이며 기존 실행 계약과 영상 전달 어댑터까지 연결한다.
6. 추가 AI는 Python으로 채울 수 없는 의미 필드에 제한한다. 요청 이유, 실제 모델, 토큰 제한과 적용 필드를 기록한다. 실패 이력은 입력/오류/모델 지문으로 통합하고 횟수를 기록한다. 반복된 미해결 의미 실패에 한해 공통 model_gateway의 FALLBACK_MODEL을 부분 보완에 사용할 수 있다. 기존 작업당 추가 보완 1회 한도와 불확실한 원격 작업 중복 실행 방지 정책은 유지한다.

## 점진적 실행 책임 이관
새 strict AI 출력에서 Python이 소유하는 프록시 color 필드를 제거했다. 이전 색상 포함 응답과 내부 실행 schema는 계속 수용한다. 좌표/크기/타이밍 필드 전체를 즉시 제거하지 않았다. 현 의미 규격만으로 복잡한 이동 종점을 안전하게 복원할 수 없는 경우가 있으므로 기존 호환 규격을 유지하고 누락 실행 필드를 먼저 복원한다.

## 직접 영상 생성 평가의 범위
실패 시 directVideoHandoff에 원문·보호 요구사항·시작 이미지 단일 전달 정책과 차단 사유를 보관한다. 현재 영상 준비 경로는 프리비즈 MP4의 sourceIdentity와 분석을 요구한다. 따라서 직접 생성으로 자동 전환하거나 유료 영상 API를 자동 호출하지 않는다. 상태는 not_ready이며 현재 경로의 프리비즈 소스 의존성 해소와 시작 이미지/에셋 매핑 검증이 필요하다. 정상 후보가 복원되면 not_required_candidate_recovered로 구분한다. 이를 완성된 프리비즈/영상으로 취급하지 않는다.

## 검증 및 제한
구형 응답, 새 색상 생략 응답, 누락 실행 수치, 의미 필드 누락, 정확한 에셋 복원, 원문 수량 독립 검사, 부분 fallback 모델 선택, 1회 보완 제한, 미구현 동작 전달, enum 오류와 단위 변환의 조합을 회귀 검사했다. 관련 기존 전체 검사에는 영상 공통 지침 길이 기대값과 missingAssets 추가 필드에 관한 기존 실패 2개가 남아 있다. 실제 유료 AI 생성/원격 렌더/최종 영상 품질 검증은 이번 작업에서 실행하지 않았다.

## 수정 파일 경로
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/contracts/requirement_ledger.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/common_scene_adapter.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_recovery.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_adapter_completion.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_adapter_recovery.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_direction.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_pipeline.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/previs/test_common_scene_adapter.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/previs/test_design_failure_policy.py`
