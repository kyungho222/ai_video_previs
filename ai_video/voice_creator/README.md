# 보이스 에셋 스튜디오

영상 서비스의 /voice-creator.html에서 한국어를 기본 언어로 사용합니다. 프로필과 음원은 ai_video/runtime/data/voice-assets 아래 SQLite와 개별 파일로 보존합니다. 샘플을 선택해 새 버전을 저장할 때 이전 버전 및 음원은 유지됩니다.

| 모델 | 설계 | 참조 음성으로 대사 생성 | 실행 |
| --- | --- | --- | --- |
| Qwen3-TTS | VoiceDesign 및 CustomVoice 프리셋 | 1.7B Base | Replicate 또는 독립 추론 워커 |
| ElevenLabs | Voice Design v4 | Eleven v4, 보이스 ID 재사용 | ElevenLabs API |

## 설정

영상 서비스 환경에 생성에 사용할 연결만 설정합니다.

- `VOICE_QWEN_URL`은 Qwen 추론 워커의 기본 URL입니다.
- `VOICE_QWEN_URL`이 비어 있으면 기존 `REPLICATE_API_TOKEN`으로 `qwen/qwen3-tts`를 사용합니다. Replicate 경로는 시드를 지원하지 않습니다.
- ELEVENLABS_API_KEY는 ElevenLabs 연동에 사용합니다.
- 운영에서는 `VOICE_STUDIO_PASSWORD`를 설정하고 TLS가 적용된 콘솔에서 사용자명 `voice`로 접속합니다. 로컬 시작·재시작 스크립트로 띄운 9000번 서버는 같은 출처의 루프백 요청에 로그인 없이 응답합니다.
- Docker Compose는 기존 SERVICE_ENV_FILE을 사용합니다.

Qwen GPU 워커 환경에 Python 3.11, GPU에 맞는 PyTorch, qwen-tts, soundfile, fastapi, uvicorn, httpx를 설치합니다. 아래 명령은 같은 머신에서 앱과 워커를 실행하는 예입니다. 별도 GPU 호스트를 사용할 때는 내부 네트워크에서만 워커 포트에 접근하도록 배치합니다.

    python -m uvicorn ai_video.voice_creator.worker:app --host 127.0.0.1 --port 9012 --workers 1

## 사용 경로

1. 기존 캐릭터 프로필을 불러오거나 보이스 특성을 입력해 후보를 생성합니다. 설계 샘플은 서울 표준어와 고정 한국어 대사를 사용하며 목표는 5초입니다. ElevenLabs Voice Design은 최소 100자 제한에 맞춰 고정 확인 문장을 덧붙이므로 실제 길이가 더 길 수 있습니다. 업로드도 지원합니다.
2. 생성 후보를 듣고 대표 음원으로 저장합니다. 기존 보이스를 선택해 설정 또는 음원을 수정하면 새 버전이 추가됩니다. 연결할 캐릭터를 선택해 기본 보이스를 지정합니다.
3. 보관함의 HappyWan 참조 등록 버튼으로 음색 참조용 영상 요청 값을 얻습니다. 화면·캐릭터 에셋은 기존 요청의 assets에 함께 넣습니다. 현재 HappyWan 음색 참조는 음원 1개를 받으며 다중 화자 음색 분리는 검증되지 않았습니다.
4. 또는 보이스 버전을 골라 확정 대사 음원을 만들고 영상용으로 등록합니다. 화자와 발화 구간을 넣은 경우 반환된 voiceClip을 기존 요청의 voiceClips 배열에 더합니다. 해당 경로에서 음원 구간은 프리비즈의 확정 큐와 일치해야 합니다. 영상 작업은 음원 에셋에 기록된 보이스 버전을 보존합니다.
5. 기본 보이스는 GET /api/voices/characters/{character_id}에서 조회할 수 있습니다. 기존 시나리오 및 영상 본문에는 보이스를 자동으로 반영하지 않습니다.

참조 음원은 모노 24 kHz WAV로 변환하고 원본 파일을 따로 보존합니다. 파생 음원은 목표 시간 주변에 무음 경계가 확인된 경우에만 저장합니다. 음원 길이와 원본 클리핑을 측정합니다. 음성 인식, 화자 임베딩 검증, 감정별 관리 및 별도 립싱크 모델은 후속 기능입니다.

- Qwen3-TTS 공식 저장소 https://github.com/QwenLM/Qwen3-TTS
- ElevenLabs Voice Design https://elevenlabs.io/docs/eleven-api/guides/how-to/voices/voice-design/
