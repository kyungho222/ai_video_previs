#!/usr/bin/env bash
# Copy this file and deploy.compose.yaml next to compose.yaml on the server.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

usage() {
    cat <<'EOF'
사용법:
  bash deploy.sh 1.0.0          이미지 빌드만
  bash deploy.sh 1.0.0 deploy   빌드 후 배포
  bash deploy.sh reload 1.0.0   기존 이미지로 배포 또는 롤백
  bash deploy.sh promote 1.0.0  reload와 동일
  bash deploy.sh push 1.0.0     빌드된 이미지를 레지스트리에 업로드
  bash deploy.sh dev            개발 이미지 빌드
  bash deploy.sh push dev       개발 이미지를 레지스트리에 업로드
  bash deploy.sh pull 1.0.0     레지스트리에서 이미지 다운로드
  bash deploy.sh logs [--since 30m]
  bash deploy.sh status
  bash deploy.sh storage-status 운영 컨테이너의 실제 저장 경로 확인
  bash deploy.sh auth-status    Higgsfield 인증 상태 확인
  bash deploy.sh down           컨테이너 중지, 볼륨 유지
EOF
}

compose() { docker compose -f compose.yaml -f deploy.compose.yaml "$@"; }
version_valid() { [[ "$1" == dev ]] || { [[ "$1" =~ ^[0-9]+\.[0-9]+\.[0-9]+([.-][a-zA-Z0-9][a-zA-Z0-9.-]*)?$ ]] && [ ${#1} -le 100 ]; }; }
require_version() {
    if ! version_valid "$1"; then echo '태그는 dev, 1.0.0 또는 1.0.0-rc1 형식이어야 합니다.' >&2; exit 1; fi
    export VERSION=$1
    if [[ "$VERSION" == dev ]]; then
        export IMAGE_REPOSITORY=${DEV_IMAGE_REPOSITORY:-registry.chatbaram.com/ai-pro-videocreate-dev}
    else
        export IMAGE_REPOSITORY=${IMAGE_REPOSITORY:-registry.chatbaram.com/ai-pro-videocreate}
    fi
    IMAGE="$IMAGE_REPOSITORY:$VERSION"
}
storage_check_script() {
    cat <<'SH'
[ "${PREVIS_HANDOFF_EXPORT:-}" = 1 ] &&
    [ "${PREVIS_HANDOFF_RUNTIME_BASE:-}" = /tmp/previs-handoff ] || {
    echo "운영 History 전송 또는 임시 경로가 설정되지 않았습니다." >&2
    exit 1
}
awk '
    $5 == "/app/ai_video/runtime" { runtime_ro = $6 ~ /^ro(,|$)/ }
    $5 == "/FileUpload" { uploads_rw = $6 ~ /^rw(,|$)/ }
    $5 == "/tmp/previs-handoff" {
        for (i = 7; i < NF; i++)
            if ($i == "-") {
                in_memory = $(i+1) == "tmpfs" && $6 ~ /^rw(,|$)/
                break
            }
    }
    $5 ~ /^\/tmp\/previs-handoff\/runtime\/(archive|recovered|video|wan|wan-inputs)(\/|$)/ {
        media_submount = 1
    }
    END {
        if (!runtime_ro) print "기존 /app/ai_video/runtime이 읽기 전용 마운트가 아닙니다."
        if (!in_memory) print "/tmp/previs-handoff에 쓰기 가능한 tmpfs가 없습니다."
        if (!uploads_rw) print "/FileUpload에 쓰기 가능한 마운트가 없습니다."
        if (media_submount) print "History 미디어 경로에 별도 마운트가 있습니다."
        if (!runtime_ro || !in_memory || !uploads_rw || media_submount) exit 1
    }
' /proc/self/mountinfo >&2
if [ "${1:-}" = prepare ]; then
    [ "${#PREVIS_HANDOFF_TOKEN}" -ge 32 ] && [ -z "${PREVIS_HANDOFF_SOURCE:-}" ] || {
        echo "운영 전송에는 전용 토큰이 필요하며 PREVIS_HANDOFF_SOURCE는 로컬 PC에 설정합니다." >&2
        exit 1
    }
    chown video:video /var/lib/previs-handoff-outbox /tmp/previs-handoff/runtime/movie
    for directory in design-assets voice-assets scenario-sessions; do
        chown video:video "/tmp/previs-handoff/runtime/data/$directory"
    done
fi
echo "저장 경로 확인 · runtime 읽기 전용 · History tmpfs · FileUpload 마운트"
SH
}

storage_status() {
    compose exec -T video sh -ec "$(storage_check_script)"
}

deploy() {
    docker image inspect "$IMAGE" >/dev/null
    compose config --quiet
    compose run --rm --no-deps --user 0 --entrypoint sh video -ec "$(storage_check_script)" -- prepare
    compose up -d --no-build
    storage_status
    echo "배포 요청 완료: $IMAGE (status 및 auth-status로 확인하세요.)"
}

auth_status() {
    compose exec -T video python - <<'PY'
import json
import sys
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

try:
    opener = build_opener(ProxyHandler({}))
    with opener.open("http://127.0.0.1:9000/api/jutsu/status", timeout=10) as response:
        auth = json.load(response)
except (URLError, TimeoutError, ValueError):
    sys.exit("컨테이너에서 Higgsfield 인증 상태를 조회할 수 없습니다.")

state = auth["state"]
print(f"Higgsfield [{state}] {auth.get('message', '')}")
sys.exit(0 if state == "connected" else 2)
PY
}

case "${1:-help}" in
    help|-h|--help) usage ;;
    logs) shift; compose logs -f "$@" video ;;
    status) compose ps ;;
    storage-status) storage_status ;;
    auth-status) auth_status ;;
    down) compose down ;;
    push|pull)
        [ "$#" -eq 2 ] || { usage; exit 1; }
        action=$1
        require_version "$2"
        compose "$action" video ;;
    reload|promote)
        [ "$#" -eq 2 ] || { usage; exit 1; }
        require_version "$2"
        deploy ;;
    *)
        [ "$#" -le 2 ] || { usage; exit 1; }
        require_version "$1"
        [ "${2:-}" = '' ] || [ "$2" = deploy ] || { usage; exit 1; }
        compose config --quiet
        if docker image inspect "$IMAGE" >/dev/null 2>&1; then
            echo "기존 이미지 태그를 새 빌드로 갱신합니다: $IMAGE"
        fi
        compose build video
        echo "빌드 완료: $IMAGE"
        if [ "${2:-}" = deploy ]; then deploy; fi ;;
esac
