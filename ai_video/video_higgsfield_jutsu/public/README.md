# 제작 도구 프론트엔드

이 폴더에는 에셋 생성, 영화 스튜디오, 숏폼 콘솔의 화면 파일이 있습니다. 세 페이지는 헤더 오른쪽의 바로가기로 이동할 수 있습니다. [공통 바로가기 스크립트](workspace-shortcuts.js) · [공통 스타일](workspace-shortcuts.css)

| 페이지 | 쓰임새 | 로컬 주소 |
| --- | --- | --- |
| [asset-creator.html](asset-creator.html) | 캐릭터·배경·사물의 이미지 디자인 시트 생성 | [에셋 생성](http://127.0.0.1:9010/asset-creator.html) |
| [movie-creator.html](movie-creator.html) | 기획부터 콘티, 클립 제작, MP4 내보내기까지 프로젝트 단위로 관리 | [영화 스튜디오](http://127.0.0.1:9000/movie-creator.html) |
| [previs-console01.html](previs-console01.html) | 개별 숏폼의 시나리오, 프리비즈, 최종 영상 제작과 작업 확인 | [숏폼 콘솔](http://127.0.0.1:9000/previs-console01.html) |

## 로컬 실행

프로젝트 루트에서 의존성을 설치한 뒤 아래 서버를 각각 실행합니다. 영화 스튜디오와 숏폼 콘솔은 9000번 서버를 공유하고 에셋 생성은 9010번 서버를 사용합니다. 공급사 설정과 FFmpeg 준비는 [프로젝트 README](../../../README.md)를 참고합니다.

```powershell
python -m uvicorn service_app:create_app --factory --host 127.0.0.1 --port 9000
```

```powershell
python -m uvicorn ai_video.asset_creator.app:create_app --factory --host 127.0.0.1 --port 9010
```

## 에셋 생성

운영 페이지는 `https://api-aipro.chatbaram.com/v1/previs/api/assets/`에 요청합니다. 숏폼과 같은 백엔드가 에셋 API를 제공하고, 운영 이력과 원본은 `ai_video/runtime/data/design-assets/<DB 이름>/`에 저장합니다. `php8.han.kr` 페이지의 기본값은 DB `dev_user`, 챗봇 ID `651ac4ef-9f0f-44d4-9f54-1062bd0194ea`, 회원 ID `kyunghol`이며 DB 기록은 켜져 있습니다. 저장된 브라우저 입력 이력이 있으면 해당 값이 우선합니다.

- 유형과 설명을 입력하면 GPT Image 2.5 Flare(High)가 16:9 PNG 디자인 시트를 생성합니다. 캐릭터는 6컷, 배경은 5컷, 사물은 3컷이며, Gemma 4 26B가 이미지의 한 줄 설명을 작성합니다.
- 같은 페이지에서 배경 설명을 바꿔 다시 생성하면 직전 배경을 편집합니다. 수정본은 이력에 별도로 저장되며 새로고침 후에는 신규 생성으로 시작합니다.
- DB 기록은 기본값이 켜짐입니다. 체크를 해제하면 사용량과 이미지 생성 로그 등록이 꺼집니다. 회원 ID 기본값은 `kyunghol`이며, 입력한 값은 브라우저에서 DB·챗봇 조합별로 기억합니다.
- 로컬 파일과 이력은 프로젝트 루트의 `generated-assets/`에 저장합니다. 운영 공개 파일은 `/FileUpload/<도메인>/<챗봇 UUID 마지막 부분>/design-asset/`에 저장하며, 공개 URL은 이미지 생성 로그에 기록합니다.
- 주요 API는 `GET /api/assets/profiles`, `POST /api/assets/generate`, `GET /api/assets/history`, `DELETE /api/assets/history`입니다. 화면 하단에서 이미지 모델의 요청과 응답을 확인할 수 있습니다. [에셋 백엔드와 운영 설정](../../asset_creator/README.md)

## 영화 스튜디오

- 프로젝트를 만든 뒤 기획과 공용 에셋을 확정하고, 시나리오와 장면별 시작 프레임을 담은 이미지 콘티를 생성합니다. 이미지 콘티에서 장면의 구도와 연출을 확인할 수 있습니다.
- 클립별 프리비즈와 최종 영상을 생성해 나란히 재생하고, 다시 생성하거나 채택할 수 있습니다. 채택한 클립의 순서와 편집을 확인한 뒤 MP4로 내보냅니다.
- 프로젝트별 버전 이력과 제작 작업 기록을 조회할 수 있습니다. 프로젝트 작업은 `/api/movies`를 사용하며, 시나리오·프리비즈·영상 생성에는 숏폼 API를 호출합니다. [화면 스크립트](movie-creator.js) · [화면 스타일](movie-creator.css)

## 숏폼 콘솔

- 시나리오를 작성하거나 불러와 프리비즈를 만들고, 대화로 보정한 뒤 최종 영상을 생성합니다. 영상 요청에는 등록한 에셋과 설정에 따른 카메라·배치 MP4 또는 공간 가이드를 사용할 수 있습니다.
- 프리비즈에는 Higgsfield 3D Jutsu 연결이 필요합니다. 콘솔 기본 영상 모델은 HappyWan이며, 선택 가능한 모델과 참조 방식은 서버 설정을 따릅니다.
- 작업 로그, 요청·응답, 생성 결과, 검증 내역, History를 콘솔에서 확인할 수 있습니다.
- 주요 API는 `POST /api/shortform/scenario`, `POST /api/previs/generate`, `POST /api/video/generate`, `GET /api/usage-history`입니다. [콘솔 스크립트](previs-console.js)
