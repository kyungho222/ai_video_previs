# 공통 의미 → 실행 어댑터 수정 및 로컬 검증

## 범위와 결론

기존 프리비즈 설계 호출의 응답 규격을 구조화된 의미 규격으로 교체했다.
특정 피아노·걷기·포옹·회전 표현을 정규식에 추가하지 않았다. 기존 시나리오
생성 응답 규격(PLAN_SCHEMA), 시나리오 생성 UI 및 사용자용 화면은 변경하지 않았다.

**외부 모델의 새 규격 응답까지 검증한 완료 상태는 아니다.** 사용자가 외부 전송을
거절하여 이후 검증은 모두 로컬에서 수행했다. 저장 원문 호환 실행과 수동으로
구조화한 테스트 입력 실행을 구분한다. 새 모델이 작성하지 않은 테스트 입력을
모델 응답 성공이나 기존 원문의 자동 복구 성공으로 보고하지 않는다.

## 변경 파일

백엔드 기준 경로: `ai_video/video_higgsfield_jutsu/python_backend/`

| 파일 | 변경 |
|---|---|
| `scenario/structured_meaning.py` | 신규. 프리비즈 전용 구조화 규격, 원자 행동·단계·공간·카메라 변환, 실제 실행 판정 |
| `scenario/production_plan.py` | 구조화 입력 보존·분기. 기존 문자열 호환 유지. 미지원 행동의 조용한 idle 변환 제거. 요구사항 보존 |
| `previs/planning/scene_pipeline.py` | 기존 단일 설계 호출에 새 규격 적용. 실행 측정 결과를 semanticConversion에 보관 |
| `previs/planning/common_scene_adapter.py` | 기존 부분 수정 경로도 구조화 입력에 맞는 규격 사용 |
| `previs/planning/scene_direction.py` | 명시한 촬영 대상 지원 및 객체 참조 검증. 출연·발화자와 카메라 대상 분리 |
| `previs/planning/scene_intent.py` | 촬영 대상 배열 순서만 달라졌을 때 잘못된 변경 경고 방지 |
| `previs/resources/overlap_motion.py` | 지지물 이탈 구간의 접촉 허용. 종료 위치가 실제로 지지물 밖인 경우만 허용 |
| `previs/resources/scene_motion.py` | 고정 카메라는 실제 위치·회전·렌즈로 검증. 피사체 이동에 따른 조준 깊이 변화를 드리프트로 오인하지 않음 |
| `shared/model_client.py` | 구조화 응답의 기본 출력 상한 6,000 설정. 실제 사용량 감소를 의미하지 않음 |

테스트: `tests/previs/test_structured_meaning.py` 신규,
`tests/previs/test_scene_direction.py` 수정,
`tests/previs/replay_structured_meaning.py` 신규 로컬 재현 도구.

## 변환 및 복구

- 행동은 capability ID·대상 ID·effector·phase로 실행한다. 같은 phase는 동시,
  다른 phase는 순차 실행한다. 이동·방향·자세·발성·제스처를 조합한다.
- 미지원 성분은 원문과 미구현 상태를 보존한다. 지원되는 다른 성분을 제거하지 않는다.
- 초기 지지·상대 위치·방향을 배치에 반영한다. 지지 상태인 인물의 상대 배치를
  변경할 때는 지지물 묶음을 이동하여 인물만 지지물에서 떨어지지 않게 한다.
- 착석 후 일어서기는 지지물 밖의 유효한 종료 위치를 탐색한다. 출구가 없으면
  미구현 진단을 남긴다. 접촉에는 도달 범위를 보완하는 이동과 reach 근사를 사용한다.
- 촬영 대상·방향·구도·이동·전환 및 단계는 독립적이다. 기본 정면에서는 가림을
  줄이는 제한된 각도 보정을 사용하며, 명시적 방향은 이 보정으로 변경하지 않는다.
- 구현·근사·최종 영상 위임·미구현·검증 불가를 분리한다. dispatch 기록만으로
  행동을 성공 판정하지 않는다. 실행 대상이 없는 상태를 의미 검증 완료로 처리하지 않는다.
- 원문 요구사항을 더 이상 빈 배열로 지우지 않는다. 구조화 요구사항과 출처·행동의
  연결을 보존한다. 이전 문자열 요구사항은 원문을 유지하고 검증 가능한 근거와 구분한다.

새 경로에는 자연어 정규식 해석을 사용하지 않는다. 기존 정상 저장 자료를 위해
이전 표현 해석기는 호환 경로에 남겼다. 첫 장면에 해석 가능한 카메라가 전혀 없으면
정적 프록시 앵커는 필요하지만, 원래 움직임을 구현한 것으로 기록하지 않는다.

## AI 호출과 검증 자료

- 새 의미 해석 AI 호출을 추가하지 않았다. 신규 생성의 기존 설계 호출 1회가 새 규격을 받는다.
- 이번 실검증에서 성공한 모델 응답·사용량 기록: **0회**.
- 최초 네트워크 연결 시도 1회는 ConnectError로 실패했다. 권한 검토도 외부 전송을
  거부했으며, 사용자 선택 이후에는 외부 호출을 하지 않았다. 자동 폴백·전체 재설계 없음.
- 기준 원본: `ai_video/runtime/archive/scene-6497bcec-7dbb-46fc-a321-7a4c896eccca.json`.
- 결과: `ai_video/runtime/structured-meaning-6497bcec/`.
  `original-meaning.json`은 저장 의미 원문이며 `annotated-reference.json`은
  **기존 AI 의미를 사람이 테스트용으로 구조화한 입력**이다.
  `reference-provenance.json`에 이를 명시했다. 프로덕션의 사례별 변환 코드가 아니다.
- `legacy/previs.mp4`와 `structured/previs.mp4`를 Blender 5.2.2에서 실행·렌더했다.
  각각 10초, 24fps, 640×360, 240프레임이며 MP4 전체 디코딩을 확인했다.
  `rendered-design.json`, `render-manifest.json`, `runtime.json`, `assessment.json`을 함께 보관했다.

## 실행 비교

| 항목 | 저장 원문 호환 재실행 | 구조화 테스트 입력 |
|---|---|---|
| 샷 / 트랙 | 4 / 7 | 7 / 19 |
| 남성 이동량 | 0m | 0.9m — 지지물 이탈 |
| 여성 이동량 | 0m | 약 2.27m |
| 카메라 | 모두 고정. 원래 이동 의도는 미구현 | 개인 샷, 회전, 후퇴. 7개 샷의 실제 움직임 검사 통과 |
| 착석 | 소파와 연결되지 않은 정적 자세 | 초기 소파 위치와 연동, 이후 기립·이탈 |
| 근사 접촉 | 없음 | reach 및 근거리 배치. 정밀 포옹 검증은 아님 |
| 요구사항 | 원래 문자열 4개 유지, 프리비즈 검증 대상 아님 | 28개 유지: 충족 4, 검증 불가 20, 최종 표현 4 |
| 동작 성분 판정 | 미구현 10 | 측정 구현 8, 근사 4, 위임 2, 미구현 2, 검증 불가 8 |
| 공간 검사 | 통과 — 요청 충족 증명 아님 | 통과 — 요청 충족 증명 아님 |
| 카메라 품질 | 첫 장면 피사체 크기 불일치 | 최종 프록시 구도 검사 통과 |
| 상호작용 종합 | 불일치 | 짧은 보완 접근의 근거 부족 경고 유지 |

수치 원본은 `comparison.json`에 있다. 원본 의미를 그대로 재사용하면 여전히
이동·포옹·카메라 이동이 복구되지 않는다. 이 경우를 정상 생성으로 인증하지 않았다.

## 미해결·검증 한계

- 실제 Gemma가 새 구조화 규격을 올바르게 반환하는지와 그 응답의 자동 생성 전체 경로는 미검증이다.
- 손가락 건반 연주, 어깨 기대기·정밀 포옹은 완료되지 않았다. reach는 뼈대 수준 근사다.
- 피아노는 여전히 기본 도형 프록시다. 특정 소품 키워드나 전용 메시를 추가하지 않았다.
- 표정·노래·음악·입 모양·실루엣 조명·페이드는 최종 표현이거나 검증 불가로 남는다.
- 접촉 구간의 추가 접근 이동은 약 3cm여서 기존 접근 검증에서 확인되지 않았다.
  실제 접촉·해부학적 자세 성공으로 판정하지 않았다.
- 수정 파일은 로컬 코드에 반영했다. 실행 중인 서비스 서버 재시작이나 최종 실사 영상 생성은 하지 않았다.

## 회귀 검증

최종 관련 **115개 테스트 통과** 및 카메라 수정 관련 67개 테스트 통과 기록을 보관했다.
최신 추가한 카메라 수정 호환 테스트까지 신규 테스트 17개는 통과했다.
전체 실행은 `regression-final.txt` 기준 **1,130 통과 / 6 실패**다. 이후 카메라
수정 호환 경로는 관련 테스트로 재검증했다. 전체 회귀 통과로 보고하지 않는다.
이미지 manifest 교체 권한 오류 2개는 별도 이미지·카메라 테스트 67개 실행에서
통과했지만 전체 실행에서 다시 나타났으므로 해결된 것으로 처리하지 않는다.

- `test_unmeasured_environment_reference_is_still_sent_to_image_editor`: 이미지 manifest 교체 중 PermissionError.
- `test_endpoint_quality_failure_keeps_generated_image_and_continues[results0-1-verified-first_last]`: 이미지 manifest 교체 중 PermissionError.

- `test_missing_background_is_identified_for_repair`: 확장된 에셋 진단 필드와 기대값 불일치.
- `test_api_scenario_previs_saved_preparation_to_real_wan_payload`: 기존 테스트가 제거된 `filter_user_prompts`를 패치하려 함.
- `test_direct_card_edit_preserves_original_plan_and_uses_effective_action`: 현재 카드 수정 시 설계 무효화 정책과 이전 기대값 불일치.
- `TokenOptimizationTests.test_shared_rules_are_compact_and_user_words_remain`: 기존 공통 규칙 길이 4,192자, 테스트 상한 3,000자.

전체 회귀가 통과했다고 보고하지 않는다. 사용자용 화면·시나리오 생성 구조를
변경하여 이 테스트들을 억지로 통과시키지 않았다.
