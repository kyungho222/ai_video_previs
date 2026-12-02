# 생성 영상 재생·다운로드·GIF

API 기준 주소: `https://api-aipro.chatbaram.com/v1/previs`.

`POST /api/video/generate`는 생성 접수 응답이다. 반환 `id`로 `GET /api/video/jobs/{id}`를 조회하고 `state=completed`일 때 아래 필드를 사용한다. 여기의 ID는 원본 프리비즈 jobId가 아니라 **최종 영상 작업 ID**다.

```json
{
  "id": "최종 영상 작업 ID",
  "state": "completed",
  "videoUrl": "/api/video/jobs/{id}/video",
  "downloadUrl": "/api/video/jobs/{id}/video?download=1",
  "gifUrl": "/api/video/jobs/{id}/gif",
  "fileName": "video-{id}.mp4",
  "gifFileName": "video-{id}.gif"
}
```

URL은 API 서버 기준 상대경로이므로 프론트 도메인이 다르면 API 기준 주소를 붙인다.

| 용도 | GET 엔드포인트 | 응답 |
|---|---|---|
| MP4 재생 | `/api/video/jobs/{id}/video` | `video/mp4`, inline |
| MP4 다운로드 | `/api/video/jobs/{id}/video?download=1` | `video/mp4`, attachment |
| GIF 다운로드 | `/api/video/jobs/{id}/gif` | `image/gif`, attachment |
| GIF 표시 | `/api/video/jobs/{id}/gif?download=0` | `image/gif`, inline |

다운로드 파일명은 `video-{id}.mp4` 또는 `.gif`이며 서버의 Content-Disposition 헤더로 제공한다. 내부 저장 경로나 시나리오 제목을 파일명으로 노출하지 않는다. 콘솔의 완료 영상 영역에 MP4·GIF 다운로드 링크를 제공한다.

## GIF 변환

첫 다운로드에서 완료된 원본 MP4를 FFmpeg로 전체 길이 변환한다. 15초 잘라내기나 -t 제한을 적용하지 않으며 15초 초과도 처리한다. 기본 10fps, 최대 너비 480px(확대하지 않음), 종횡비 유지, 128색, 무한 반복이다. GIF에는 음성이 없다.

전체 프레임을 메모리에 모으지 않도록 팔레트 생성·영상 변환을 두 번의 순차 실행으로 나눈다. 요청 간 동일 결과를 재사용하되 원본 파일 해시가 바뀌면 새로 변환한다. CPU 변환 동시 실행은 최대 2개이며 동일 작업의 중복 요청은 직렬화한다. 변환 프로세스당 제한 시간은 120초다. 길이가 길면 변환 시간과 파일 용량이 증가하며 제한 시간 내에 완료하지 못하면 오류를 반환한다. 서버는 이를 영상 생성 요청으로 재전송하지 않는다.

진행 중·없는 작업은 404, 만료 원본은 410, 변환 실패는 422, FFmpeg 실행 불가·시간 초과는 503이다. GIF 오류가 기존 MP4 상태를 실패로 바꾸지는 않는다.

2026-12-02 검증: 실제 FFmpeg로 16.4초 테스트 MP4를 GIF로 변환하고 전체 지속시간·캐시 재사용을 확인했다. HTTP 형식·파일명·만료·미완료 처리 및 기존 API 회귀 검증을 수행했다. 사용자 생성 영상의 실제 GIF 변환이나 운영 배포는 수행하지 않았다. 서버는 재시작하지 않았다.
