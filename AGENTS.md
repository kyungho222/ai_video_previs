# 검토용 산출물 저장 규칙

- 수동 분석, 로컬 검증, 일회성 리뷰에서 만드는 영상, 프레임 이미지, 접촉 시트, 요청·응답 JSON 및 임시 스크립트는 모두 프로젝트 루트의 `review-artifacts/` 아래에 저장한다.
- 작업별로 `review-artifacts/<job_id 또는 날짜-검토명>/`을 만들고 저장 전에 부모 폴더를 생성한다.
- 프로젝트 루트에 `review-*`, `previs-*` 등 검토용 파일이나 표본 폴더를 생성하지 않는다.
- 새로운 검토 스크립트의 기본 출력 경로도 `review-artifacts/` 하위로 설정한다.
- 서비스가 생성하는 History 연결 원본, 에셋, DB 및 인증 데이터는 기존 `ai_video/runtime/` 저장 규칙을 유지한다. 검토용 사본만 이 폴더에 둔다.
- `review-artifacts/`는 Git 및 Docker 빌드에서 제외한다.
