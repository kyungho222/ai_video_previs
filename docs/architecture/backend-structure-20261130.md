# Python backend 기능별 구조

2026-11-30 승인한 디렉터리 구조를 적용했습니다. 기존 최신 소스를 이동하고 import와 테스트 mock 경로를 수정했습니다. API 주소, 프롬프트, 모델 선택, AI 호출 횟수, 보정 횟수, 저장 형식은 변경하지 않았습니다.

## 관리 기준

| 경로 | 책임 |
| --- | --- |
| `app.py` | FastAPI 앱 조립과 정적 페이지 연결. 기존 `create_app`, `create_api_router` 진입점 유지 |
| `api/` | 외부 요청 처리, 요청 검증, 서비스 의존성 및 작업 수명 관리 |
| `scenario/` | 시나리오 생성과 시나리오 세션 |
| `contracts/` | 장면·실행·에셋 등 단계 간 데이터 규격 |
| `assets/` | 에셋 분석·식별·매핑과 시작 이미지 준비 |
| `previs/planning/` | 장면 설계, 관계·배치·타임라인, 설계 복원 |
| `previs/motion/` | 객체의 행동·접촉·이동과 공간 동작 |
| `previs/camera/` | 카메라 전용 참조 처리 |
| `previs/execution/` | 원격 프로그램 구성·실행, 도구 호출, 체크포인트 |
| `previs/validation/` | 생성 코드·장면·시각 검증과 결과 마무리 |
| `previs/resources/` | 원격 Blender에 전달되는 코드와 지침. 서버 Python과 구분 |
| `video/preparation/` | 영상 모델에 전달할 입력 준비 |
| `video/prompts/` | 공통 프롬프트, 캐릭터·음성·음악 정책 |
| `video/providers/` | Wan 등 공급사 전용 호출 |
| `video/validation/` | 영상 생성 입력·출력 검증 |
| `safety/` | 프롬프트 인젝션·수위 판정 |
| `storage/` | 작업·미디어·History 저장, 저장소 인터페이스 |
| `usage/` | 모델별 사용량·비용 산정과 DB 기록 |
| `shared/` | 경로·설정·모델 HTTP 호출·오류·로그 |

프리비즈의 계획과 카메라 코드를 큰 파일로 재합치거나 기존 실행 경로를 삭제하지 않았습니다. 이번 단계는 관리 구조와 앱 진입점의 책임 분리입니다. 대형 파일의 내부 분해와 이전 실행 경로의 제거는 별도 변경으로 진행합니다. `shared/whoami.py`는 기존 파일의 이동이며, 사용하지 않는 외부 의존성을 새로 활성화하지 않았습니다.

## 경로 유지

`shared/paths.py`가 `FEATURE_ROOT`와 `RESOURCE_ROOT`를 관리합니다. 기본 runtime 위치는 기존 `ai_video/runtime/`, public은 `ai_video/video_higgsfield_jutsu/public/`입니다. 테스트에서 주입하는 별도 저장 경로도 유지합니다. `remote_scene_program.py`와 `scene_result_transport.py`는 같은 실행 패키지에 있어 원격 코드 조립이 유지됩니다.

Dockerfile의 기존 `COPY . .`는 새 하위 패키지와 Blender 리소스를 포함합니다. 실제 이미지 빌드는 별도로 수행해야 합니다. 변경된 파일만 덧붙이지 말고 제거된 이전 파일도 반영하거나 새 이미지로 배포하십시오. 인증 정보·환경 변수·runtime 자료는 이동 대상에 포함하지 않았습니다.

## 테스트

테스트는 프로젝트 루트 `tests/` 아래 기능별로 관리합니다. `tests/architecture/`에서 패키지 배치, 리소스·runtime 경로, 앱 HTTP·정적 파일·API 경로를 확인합니다. 테스트용 import, mock 경로와 프로젝트 기준 상대 경로도 이동에 맞추었습니다.

```bash
python -B -m pytest tests -q -p no:cacheprovider
python -B -m pytest tests/architecture tests/usage tests/scenario -q -p no:cacheprovider
```

검증 결과: 이동 전 697 passed / 2 failed, 이동 후 실제 프로젝트 700 passed / 동일한 기존 2 failed. 새 구조·경로·HTTP 검증 3개를 추가했습니다. 기존 실패는 `test_shared_rules_are_compact_and_user_words_remain`의 공통 지시 길이 기대값(4107 대 3000)과 `test_missing_background_is_identified_for_repair`의 진단 필드 기대값 차이입니다. 구조 변경에서 두 동작은 수정하지 않았습니다. 유료 AI 생성과 실제 DB 등록은 이번 검증에 사용하지 않습니다.

## 기존 파일 → 새 파일

아래 경로는 모두 `ai_video/video_higgsfield_jutsu/python_backend/` 기준입니다. 내부 Python 모듈을 직접 참조하는 스크립트는 새 경로로 변경해야 합니다. 기존 평면 import 경로를 유지하는 중복 파일은 만들지 않았습니다.

| 기존 | 새 경로 |
| --- | --- |
| `actor_object_actions.py` | `previs/motion/actor_object_actions.py` |
| `actor_scene_constraints.py` | `previs/motion/actor_scene_constraints.py` |
| `agent.py` | `previs/agent.py` |
| `ai_usage.py` | `usage/ai_usage.py` |
| `analysis_sheet.py` | `assets/analysis_sheet.py` |
| `asset_analysis_contract.py` | `contracts/asset_analysis_contract.py` |
| `asset_diagnostics.py` | `assets/asset_diagnostics.py` |
| `asset_mapping_inventory.py` | `assets/asset_mapping_inventory.py` |
| `asset_object_bindings.py` | `assets/asset_object_bindings.py` |
| `asset_roles.py` | `assets/asset_roles.py` |
| `audio_policy.py` | `video/prompts/audio_policy.py` |
| `bgm.py` | `video/preparation/bgm.py` |
| `camera_reference.py` | `previs/camera/camera_reference.py` |
| `canonical_scene.py` | `contracts/canonical_scene.py` |
| `character_asset_policy.py` | `assets/character_asset_policy.py` |
| `character_direction.py` | `video/prompts/character_direction.py` |
| `character_sheet_adapter.py` | `assets/character_sheet_adapter.py` |
| `cloud_python.py` | `previs/execution/cloud_python.py` |
| `code_validation.py` | `previs/validation/code_validation.py` |
| `common_scene_adapter.py` | `previs/planning/common_scene_adapter.py` |
| `contract_validation.py` | `contracts/contract_validation.py` |
| `creative_policy.py` | `previs/planning/creative_policy.py` |
| `execution_contract.py` | `contracts/execution_contract.py` |
| `execution_delivery.py` | `previs/execution/execution_delivery.py` |
| `guide_gate.py` | `video/preparation/guide_gate.py` |
| `job_repository.py` | `storage/job_repository.py` |
| `layout_mapping_geometry.py` | `assets/layout_mapping_geometry.py` |
| `mapping_coordinates.py` | `assets/mapping_coordinates.py` |
| `mapping_identity.py` | `assets/mapping_identity.py` |
| `media_archive.py` | `storage/media_archive.py` |
| `memory_db.py` | `storage/memory_db.py` |
| `model_client.py` | `shared/model_client.py` |
| `object_union.py` | `previs/planning/object_union.py` |
| `pipeline_log.py` | `shared/pipeline_log.py` |
| `previs_diagnostics.py` | `previs/validation/previs_diagnostics.py` |
| `previs_execution.py` | `previs/execution/previs_execution.py` |
| `previs_finalization.py` | `previs/validation/previs_finalization.py` |
| `previs_planning.py` | `previs/planning/previs_planning.py` |
| `previs_reference.py` | `previs/planning/previs_reference.py` |
| `previs_timeline.py` | `previs/planning/previs_timeline.py` |
| `previs_visual_review.py` | `previs/validation/previs_visual_review.py` |
| `previs_workers.py` | `previs/planning/previs_workers.py` |
| `prompt_filter.py` | `safety/prompt_filter.py` |
| `prop_layout.py` | `previs/planning/prop_layout.py` |
| `python_code_transport.py` | `previs/execution/python_code_transport.py` |
| `reference_audio.py` | `video/preparation/reference_audio.py` |
| `remote_execution_checkpoint.py` | `previs/execution/remote_execution_checkpoint.py` |
| `remote_scene_execution.py` | `previs/execution/remote_scene_execution.py` |
| `remote_scene_program.py` | `previs/execution/remote_scene_program.py` |
| `remote_tools.py` | `previs/execution/remote_tools.py` |
| `repositories.py` | `storage/repositories.py` |
| `requirement_ledger.py` | `contracts/requirement_ledger.py` |
| `retention_policy.py` | `storage/retention_policy.py` |
| `review_images.py` | `shared/review_images.py` |
| `scenario_admission.py` | `safety/scenario_admission.py` |
| `scenario_session.py` | `scenario/scenario_session.py` |
| `scenario_snapshots.py` | `video/preparation/scenario_snapshots.py` |
| `scene_adapter_completion.py` | `previs/planning/scene_adapter_completion.py` |
| `scene_background.py` | `previs/planning/scene_background.py` |
| `scene_compiler.py` | `previs/execution/scene_compiler.py` |
| `scene_contract.py` | `contracts/scene_contract.py` |
| `scene_correction.py` | `previs/planning/scene_correction.py` |
| `scene_direction.py` | `previs/planning/scene_direction.py` |
| `scene_flow.py` | `previs/planning/scene_flow.py` |
| `scene_intent.py` | `previs/planning/scene_intent.py` |
| `scene_interactions.py` | `previs/motion/scene_interactions.py` |
| `scene_pipeline.py` | `previs/planning/scene_pipeline.py` |
| `scene_recovery.py` | `previs/planning/scene_recovery.py` |
| `scene_relations.py` | `previs/planning/scene_relations.py` |
| `scene_response_adapter.py` | `previs/planning/scene_response_adapter.py` |
| `scene_result_transport.py` | `previs/execution/scene_result_transport.py` |
| `scene_revision.py` | `previs/planning/scene_revision.py` |
| `scene_state.py` | `previs/planning/scene_state.py` |
| `sheet_layout.py` | `assets/sheet_layout.py` |
| `shortform_routes.py` | `api/scenario/router.py` |
| `shortform_scenario.py` | `scenario/shortform_scenario.py` |
| `source_asset_identity.py` | `assets/source_asset_identity.py` |
| `spatial_guides.py` | `assets/spatial_guides.py` |
| `spatial_motion.py` | `previs/motion/spatial_motion.py` |
| `stage_usage.py` | `usage/stage_usage.py` |
| `store.py` | `storage/store.py` |
| `usage_database.py` | `usage/usage_database.py` |
| `usage_history.py` | `storage/usage_history.py` |
| `usage_registration.py` | `usage/usage_registration.py` |
| `vehicle_roads.py` | `previs/motion/vehicle_roads.py` |
| `video_common.py` | `video/video_common.py` |
| `video_errors.py` | `shared/video_errors.py` |
| `video_generation.py` | `video/video_generation.py` |
| `video_media.py` | `storage/video_media.py` |
| `video_models.py` | `video/video_models.py` |
| `video_policy.py` | `video/prompts/video_policy.py` |
| `video_preparation.py` | `video/preparation/video_preparation.py` |
| `video_prompt.py` | `video/prompts/video_prompt.py` |
| `video_results.py` | `video/video_results.py` |
| `video_routes.py` | `api/video/router.py` |
| `video_validation.py` | `video/validation/video_validation.py` |
| `voice_diagnostics.py` | `video/validation/voice_diagnostics.py` |
| `wan.py` | `video/providers/wan.py` |
| `wan_pricing.py` | `usage/wan_pricing.py` |
| `whoami.py` | `shared/whoami.py` |
| `work_settings.py` | `shared/work_settings.py` |
| `app.py: Service` | `api/service.py: Service` |
| `app.py: create_api_router` | `api/router.py: create_api_router` (app에서 재노출) |
| `app.py: 설정 상수` | `shared/settings.py` |
| `resources/` | `previs/resources/` |

## 라우터 분리 후속 적용

라우터 정의와 등록은 기능별 `router.py`로 분리했습니다. [라우터 구성·파일 이동표](router-structure-20261130.md)를 참고하세요. `app.py`와 `service_app.py`는 조립만 수행하고, 저장소·영상 실행 모듈에는 엔드포인트 등록 코드를 두지 않습니다.
