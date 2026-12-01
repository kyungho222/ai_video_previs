# Router 구성

2026-11-30 라우터 코드의 기능별 분리를 적용했습니다. 기존 API 주소·응답·보안 검사·업로드 제한·작업 수명 관리를 유지합니다.

| 경로 | 책임 |
| --- | --- |
| `python_backend/api/router.py` | 단일 서비스 생성, lifespan, Origin 검증, 하위 라우터 조립, 기존 API 별칭 |
| `python_backend/api/scenario/router.py` | 시나리오 생성·갱신 |
| `python_backend/api/previs/router.py` | 프리비즈 생성·조회·수정·재개·모델 목록 |
| `python_backend/api/video/router.py` | 에셋 등록·조회, 영상 생성·작업 조회·결과 제공 |
| `python_backend/api/history/router.py` | History 조회·삭제·메모·숨기기·영구 보관 |
| `python_backend/api/media/router.py` | 프리비즈 MP4 업로드·조회, 보관 영상 제공 |
| `python_backend/api/console/router.py` | health·콘솔·정적 파일·단독 실행용 catch-all |
| `ai_video/jutsu_auth/router.py` | Higgsfield 상태·연결·OAuth 콜백 |

위 표에서 `python_backend`는 `ai_video/video_higgsfield_jutsu/python_backend`입니다. 저장소 구현은 `storage/`, 영상 실행은 `video/`, 서비스 수명과 의존성은 `api/service.py`에 유지합니다. 라우터는 현재 서비스와 동일한 영상 매니저를 받아 History를 조회합니다. 관리 매니저나 인증 작업을 추가 생성하지 않습니다.

기존 `app.create_api_router`, `app.create_app`, `service_app:create_app` 진입점은 유지합니다. `storage.video_media.create_previs_upload_router`와 `video.video_generation.create_video_router`를 직접 가져오는 내부 코드는 각각 `api.media.router`, `api.video.router`로 변경해야 합니다. Wan 호환 진입점은 새 영상 라우터에 위임합니다.

## 변경 전 파일 → 변경 후 파일

- `api/shortform_routes.py` → `api/scenario/router.py`
- `api/video_routes.py` → `api/video/router.py`
- `api/previs_routes.py` → `api/router.py` + `api/previs/router.py` + `api/history/router.py` + `api/media/router.py`
- `storage/video_media.py`의 업로드 라우터 → `api/media/router.py`
- `app.py`, `service_app.py`의 health·정적 파일 라우터 → `api/console/router.py`
- `ai_video/jutsu_auth/routes.py` → `ai_video/jutsu_auth/router.py`

## 검증

119개 API 경로의 순서·메서드·상태 코드·의존성·라우트 클래스 및 OpenAPI 전체가 변경 전과 같습니다. 41개 데코레이터 엔드포인트의 함수 본문과 인자를 AST로 비교했습니다. History 매니저 주입과 콘솔 등록 대상의 app→router 이동 외에 처리 로직 변경은 없습니다. 저장 경로·DB·모델·프롬프트·AI 재시도 설정은 변경하지 않습니다.

`tests/architecture/test_router_ownership.py`는 라우터 소유권과 구성 파일을 확인하고, 서비스 진입점을 import하는 시점에 백엔드가 먼저 로딩되지 않도록 검사합니다. 환경변수는 기존과 동일하게 백엔드 초기화 전에 로드합니다.

```bash
python -B -m pytest tests -q -p no:cacheprovider
python -B -m pytest tests/architecture -q -p no:cacheprovider
```

기존 공통 프롬프트 길이 기대값과 에셋 진단 필드 기대값 테스트 2개는 이번 작업 범위에서 수정하지 않았습니다. 실제 공급사 생성이나 DB 기록은 테스트에 사용하지 않습니다. 서버에 반영할 때는 새 라우터 폴더 전체를 포함하고 제거된 이전 소스도 반영해 이미지를 재빌드해야 합니다.

최종 실제 프로젝트 전체 테스트: **706 passed / 기존 실패 2개**. 라우터·시나리오·사용량·수정/재개 관련 집중 검증 116개가 통과했고, 로컬 서버의 health·콘솔·History JS 응답과 Higgsfield 연결을 확인했습니다. 동시에 변경된 접촉 검증 코드는 보존했으며 최종 전체 검증에서 통과했습니다.
