# 공통 공간 프리비즈 선택

`POST /api/previs/generate`에서 `previsMode: "gemma_json"`과 `previsExecution: "spatial_v1"`을 함께 지정한다. 선택값을 생략한 작업은 기존 JSON 경로를 사용한다. 운영 기본값은 유지한다. 확정 공간이 입력되지 않았거나 승인 불가능한 설계를 기존 경로로 자동 전환하지 않는다.

`spatialLayout`은 `space`, `cast`, `shots`를 받는다. `space`는 로컬 좌표계의 범위, 보행 영역, 지점, 가구와 장애물 정보를 사용한다. `cast`는 고유 ID와 등록된 시작 지점, `shots`는 전체 작업 길이를 겹치거나 비우지 않고 덮는 촬영 구간과 대상을 제공한다. 초기 버전은 확정된 단일 공간을 받는다. 복수 공간 입력을 자동으로 한 공간으로 합치지 않는다.

`GET /api/jobs/{jobId}/source`에서 실제 선택한 실행 구조와 공간 버전, `modelCallTrace`, `requiredActionTrace`, 모델 출력, 통과한 설계 항목, 실패 항목, 부분 실행 진단을 조회한다. 부분 실행은 원인 분석 자료이며 승인된 프리비즈 입력으로 취급하지 않는다. 필수 실행 검증을 통과한 프리비즈는 기존 원격 Blender 프로젝트와 영상 제출 경로를 사용한다.
