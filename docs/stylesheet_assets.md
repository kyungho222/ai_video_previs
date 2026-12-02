# 디자인시트 이미지 가져오기

프리비즈 결과의 **영상모델로 영상 생성 → 참고 에셋(선택) → 이미지 가져오기 · 디자인시트**에서 사용한다. 목록은 배경·사물·캐릭터로 나누고 이름·설명·등록 host를 표시한다. 디자인시트용 dbname 입력은 없다.

## API

- 목록: `GET /api/video/stylesheets?offset=0&limit=60`
- 유형 필터: `role=background`, `object`, `character`
- 다음 페이지: 반환 `nextOffset` 사용
- 개별 가져오기: `POST /api/video/stylesheets/13/import` (본문 불필요)
- 콘솔은 선택 시 다운로드하지 않고 최종 `/api/video/generate` 제출 시에만 가져온다.

완료된 프리비즈의 jobId와 선택한 디자인시트만 전달할 수 있다.

```json
{
  "jobId": "83a9b417-8818-46b7-9fd7-dbe7946c1794",
  "category": [
    {"type": "사람", "stylesheetid": 13},
    {"type": "사물", "stylesheetid": 10}
  ]
}
```

`requestId`를 생략하면 서버가 UUID를 생성하고 응답의 `requestId`와 기존 `id`로 반환한다. 상태 조회는 `/api/video/jobs/{id}`를 사용한다. 최상위 jobId는 `source: {jobId, mediaIndex: 0}`으로 변환하며 기존 source 형식도 유지한다.

`prompt` 생략 시 저장된 프리비즈의 시나리오, `duration` 생략 시 프리비즈 길이, `aspect` 생략 시 저장된 화면비를 상속한다. `resolution` 기본값은 `480P`다. 기존 명시적 설정 요청은 계속 지원한다. 시나리오나 길이가 없으면 임의 값으로 대체하지 않고 설명과 함께 400을 반환한다. 상속한 화면비는 실제 공급사 요청의 ratio에도 적용한다. requestDefaults 메타데이터에 상속 항목과 원본을 남긴다.

기존 requestId를 명시한 재요청은 이전 접수 설정을 활용한다. 서버 생성 ID를 받지 못한 경우 같은 POST를 자동으로 반복하지 않는다. 콘솔은 이 경우 작업 목록을 조회하며, 새 버튼 클릭은 별도의 생성 요청이 된다.

`dbname` 또는 디자인시트 전용 `db_name`을 전달하지 않는다. 기존 시나리오·사용량 기록용 `db_name`은 독립적인 기능이며 파일 경로 결정에 사용하지 않는다. 클라이언트가 host나 서버 경로를 전달할 필요도 없다.

`category`는 배열이다. 같은 객체에서 `stylesheetid` 키를 반복하면 앞선 값이 소실된다. `사람`·`인물`·`캐릭터`·`character`·`person`은 캐릭터, `배경`·`background`는 배경, `사물`·`object`는 사물로 처리한다. `stylesheetId`도 호환되며 숫자 문자열은 정수로 정규화한다.

## DB 조회와 host 기반 경로

고정된 `chatty.stylesheet`를 읽기 전용으로 조회하며 `id`, `host`, `type`, `intro`, `image_path`를 사용한다. 목록 표시에는 `category_name`, 추적에는 `updated_at`도 활용한다. 콘솔에 인증된 회원 컨텍스트가 없어 기본제공(`user_id='0'`)이며 사용 중·미삭제인 항목만 제공한다. 요청 유형과 실제 등록 유형은 일치해야 한다. `intro`는 기존 에셋의 `appearance` 설명으로 전달한다.

| DB의 host | 그룹 | FTP 디렉터리 |
|---|---|---|
| `admin.chatty.kr` | 채티관리자 | `/home/chatty.kr/admin/ai/uploaded_files/stylesheet` |
| `php8.han.kr` | 일반 계정 | `/home/php8.han.kr/www/ai/uploaded_files/stylesheet` |
| `test.han.kr` | 일반 계정 | `/home/test.han.kr/www/ai/uploaded_files/stylesheet` |
| `aniestkh.han.kr` 등 | 일반 계정 | `/home/{host}/www/ai/uploaded_files/stylesheet` |

일반 계정은 각각의 DB host로 `/home/{host}`를 구성한다. php8 저장소를 공통으로 사용하거나 다른 host 경로로 대체하지 않는다. DB host는 그룹 판별용이며 실제 FTP 접속 서버와 계정은 서버 환경설정만 사용한다. 누락되거나 잘못된 host는 거부하고 다른 경로로 추측·재시도하지 않는다. 기존 일반 계정 일괄 비활성화는 해제한다.

같은 요청에 관리자·일반 에셋이 섞여 있어도 각각의 그룹 저장소를 사용한다. 사용 중·미삭제·기본제공 여부, DB 유형, 이미지 형식·해상도 등 기존 검증은 유지한다. 관리자의 ID 5는 파일 읽기에는 성공했지만 132×128로 기존 최소 해상도에 미달하고, ID 7은 파일이 존재하지만 사용 중지 상태이므로 이 규칙 변경만으로 영상 입력에 허용되지는 않는다.

## 파일 처리 및 재요청

목록 조회·선택은 메타데이터만 사용한다. 최종 생성 요청 시 FTP 원본을 가져와 기존 이미지 검증·원본 바이트 저장 기능을 호출한 뒤 공간 가이드와 영상 생성에 전달한다. 비밀번호와 서버 디렉터리는 프론트로 전달하지 않는다. 파일 형식·크기 20MB·해상도·경로 문자 검사를 적용한다.

기존 수동 업로드는 `assets` UUID 배열로 함께 전달할 수 있다. 수동 이미지와 디자인시트는 합계 최대 10개다. 최종 이미지 번호는 수동 업로드 다음에 디자인시트 순서이며 콘솔도 같은 순서로 표시한다.

접수된 작업에는 `stylesheetSelection`과 `stylesheetAssetIds`를 보존한다. 동일 requestId로 다시 요청하면 등록된 이미지를 재사용하며 FTP 다운로드를 반복하지 않는다. 같은 requestId의 선택을 변경하면 409를 반환한다. 이전에 db_name을 포함해 저장된 선택 기록도 category가 같으면 기존 등록 이미지를 재사용한다.

## 서버 설정 및 검증

기존 `MARIA_DB_HOST`, `MARIA_DB_PORT`, `MARIA_DB_USER`, `MARIA_DB_PASSWORD`, `FTP_HOST`, `FTP_PORT`, `FTP_USER`, `FTP_PASSWORD`를 사용한다. 선택 설정 `FTP_TLS=true`는 명시적 FTPS를 사용한다. 인증·접근 오류를 자동 반복하지 않는다.

2026-12-02: 관리자 경로에서 ID 5·7 원본 읽기 및 일반 php8 경로의 ID 13 원본 읽기를 확인했다. test 경로에서 ID 10 원본 읽기를 확인했다. aniestkh 경로는 구성되지만 실제 디렉터리·파일 존재는 확인하지 않았다. 새 코드 경로에 대한 그룹 분기·이미지 저장 회귀 검증을 수행했으며 실제 유료 영상 생성과 서버 재시작은 수행하지 않았다.
