# 개발 문서 목록

기능별 문서와 과거 검증 기록입니다. 날짜가 포함된 문서는 작성 당시의 코드와 결과를 기준으로 합니다.

## 백엔드·라우터 구조

- [Python backend 기능별 구조](architecture/backend-structure-20261130.md)
- [Router 구성](architecture/router-structure-20261130.md)
- [Higgsfield 3D Jutsu 인증·복구 모듈](architecture/jutsu-authentication.md)

## 시나리오 생성

- [시나리오 생성 모듈 구성](scenario/scenario-modules-20261201.md)

## 프리비즈 설계·실행·복구

- [에셋 연결·가시성·매핑 계약 개선 및 실검증](previs/asset-link-lifecycle-result-20261201.md)
- [단계별 AI 입력 및 최종 영상 조합 개선·실제 Wan 검증](previs/prompt-input-optimization-result-20261201.md)
- [AI 응답 자동 복구 적용 및 실제 실행 검증](previs/response-recovery-result-20261201.md)
- [Python 공백 제한 생성 문법 적용·검증](previs/python-grammar-result-20261201.md)
- [JSON Schema 출력 안정화 및 서버 설정 검토](previs/structured-output-stability-20261201.md)
- [AI 반환 데이터 무결성 및 복구 검증](previs/ai-data-integrity-20261201.md)
- [의미 중심 시나리오의 Python 직접 실행 변환 (2026-11-30)](previs/semantic_scenario_compiler_20261130.md)
- [공통 의미 → 실행 어댑터 수정 및 로컬 검증](previs/structured_meaning_execution_20261201.md)
- [AI 관계 의미 및 필수 검증 조건 개선 (2026-11-30)](previs/source_relation_validation_20261130.md)
- [자동 생성 지지면의 음수 Z 좌표 수정 (2026-11-30)](previs/generated_support_ground_fix_20261130.md)
- [기존 설계 재사용·카메라 자동 복구 개선](previs/reuse_camera_recovery_20261130.md)

## 공통 파이프라인·안정화

- [AI 설계 실패 대응 및 대체 생성 (2026-11-30)](pipeline/ai_design_recovery_policy_20261130.md)
- [AI 요청 및 반환 구조 개선 (2026-11-30)](pipeline/ai_request_response_improvements_20261130.md)
- [공통 어댑터·영상 파이프라인 개선 — 2026-11-30](pipeline/common_pipeline_improvements_20261130.md)
- [AI 설계 오류 공통 안정화 · 2026-12-01](pipeline/common_stabilization_20261201.md)
- [의미 설계·Python 실행 규격·에셋 권한 분리 · 2026-12-01](pipeline/semantic_authority_20261201.md)

## 사용량·DB·토큰 최적화

- [AI 사용량 DB 연결 및 테이블 확인 기록](usage/ai-usage-database.md)
- [사용량 등록 복원 · 2026-11-25](usage/usage-restoration-20261125.md)
- [2026-11-25 숏폼 토큰 최적화 실행 결과](usage/token-optimization-20261125.md)

## 실행 경로 감사

- [실제 실행 경로 감사 및 중복 구조 정리](audits/execution_audit_20261201.md)
- [실행 경로 감사 인벤토리 (JSON)](audits/execution_audit_inventory_20261201.json)
