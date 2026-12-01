# AI 관계 의미 및 필수 검증 조건 개선 (2026-11-30)

## 실제 적용
- 공통 AI 반환 어댑터와 오류 복원 경계에서 관계 유형·evidence·원문 의미를 대조한다. 문장이 인용되었다는 이유만으로 지지/부착/접촉/종속 이동을 입증하지 않는다. 잘못되거나 근거를 확인하지 못한 AI 물리 제안은 실행 조건에서 제외하고 원래 제안과 이유를 relationMeaning에 보관한다.
- 이미 명시적으로 작성된 저수준 실행 계약은 유지한다. 새 AI 후보는 이 API 전에 의미 판정을 거친다. 기존의 순환/부모 충돌, 실제 관통 및 기하 검증을 해제하지 않았다.
- supported_by의 발/밑면 지지와 착석 자세를 구분한다. 표면 위 착석은 기존 초기 자세 프록시와 support_top 계산으로 처리한다. 최초 착석은 명시적 상태 변경 전까지 상속하며 scope=entire가 없어도 초기 자세로 적용한다.
- heldBy 소품에는 중복 강체 부착/부모 이동 바인딩을 만들지 않는다. 인간끼리 함께 걷는 것은 강체 부모-자식 이동으로 바꾸지 않는다. 기존 소유와 개별 동작은 유지한다.
- 상대 배치의 entire는 지속 지시 근거가 없으면 initial로 좁힌다. 모델의 entire만으로 전체 타임라인을 고정하지 않는다.
- 필수 요구사항 원장에서도 같은 관계 의미 판정을 사용한다. 불일치하는 물리 조건과 단순 자세를 stationary로 오해한 조건은 recommended/unverified로 분리한다. 실제 사용자 관계의 필수 측정 검증은 유지한다.
- 거부된 관계 값이 최종 영상 지시로 다시 강제되지 않게 source_quote_only로 전달한다. 원문은 유지하고 잘못된 관계값은 제외한다.
- 스키마에서 유일하게 확인되는 필드명 대소문자/밑줄/하이픈과 enum 변형을 공통 정규화한다. 이중 필드 충돌은 덮어쓰지 않는다. 원본 반환은 보존한다.
- 참조되지 않고 기하 정보도 없는 잘못된 환경/경로 메타데이터만 제거한다. 유효한 정적 바닥과 실제 경로, 복원 가능한 명시적 별칭은 유지한다.
- 원문 인용 대사·화자·순서·동시 발언을 영상의 캐릭터/음성 계약으로 직접 전달한다. AI 행동/대사 목록이 비어도 유지한다. 최신 사용자 대사와 음성 억제/교체 요청이 우선한다. 발화 길이 충돌 경고는 원문이나 요청 길이를 삭제/변경하지 않는다.

## 유지 정책 및 범위
추가 AI 호출 없이 Python에서 보정한다. 기존 의미 부분 보완 1회 한도, 시작 이미지 단일 전달, 동일 장면의 상태 상속, 부분 복구·원격 재측정 및 중복 실행 방지는 유지한다. 새 장면은 관계 제거 후 기존 어댑터에서 객체/소품/동작/카메라를 재계산하고 실제 실행 검증 경로로 진행한다. 이미 확정된 원격 장면을 무조건 삭제하거나 재생성하지 않는다.

관계 판정은 보수적 어휘·근거 규칙으로, 모든 언어·복잡한 대명사·역할을 완전히 이해했다는 인증은 아니다. 확인할 수 없는 AI 관계를 필수 조건으로 만들지 않고 원문과 미확인 이력을 보존한다. 이번 작업에서 신규 유료 AI 생성/원격 렌더/최종 영상 품질 검증은 실행하지 않았다. 기존 전체 검사 중 영상 공통 지침 길이와 missingAssets 필드 기대값 관련 실패 2개는 별도로 남아 있다.

동시에 변경된 영상 준비 코드의 시나리오 연결은 보존하고 이번 대사 전달 호출만 병합했다.

## 수정 파일 경로
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/relationship_adapter.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/common_scene_adapter.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/contracts/requirement_ledger.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/contracts/canonical_scene.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/video/prompts/character_direction.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/video/preparation/video_preparation.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_reference_adapter.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/ai_video/video_higgsfield_jutsu/python_backend/previs/planning/scene_recovery.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/previs/test_requirement_ledger.py`
- `C:/Users/COM-BCAEO/Documents/mymymymy/company/ai_video_service_previs/tests/previs/test_source_relation_policy.py`
