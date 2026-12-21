#!/usr/bin/env bash
# Один локальный ASR-контейнер и API. Ctrl+C останавливает оба процесса.
set -euo pipefail
cd "$(dirname "$0")/../.."
export VASYA_ASR_PROVIDER=${1:-${VASYA_ASR_PROVIDER:-$(<server/deploy/asr-provider)}}
export VASYA_ASR_MODE=recording
: "${VASYA_AUTH_TOKEN:?Задайте VASYA_AUTH_TOKEN для API}"

case "$VASYA_ASR_PROVIDER" in
    tinyasr)
        image=shepni-tinyasr:525b2b7-v2
        port=37613
        ;;
    gigaam4|openramble)
        files=(server/deploy/Dockerfile.models server/__init__.py server/asr_service/*.py)
        tag=$(sha256sum "${files[@]}" | sha256sum | cut -c1-12)
        image="vasya-$VASYA_ASR_PROVIDER:local-$tag"
        port=8002
        if ! docker image inspect "$image" >/dev/null 2>&1; then
            cache=server/bench/.local-asr
            if [[ $VASYA_ASR_PROVIDER == gigaam4 ]]; then
                weights="$cache/giga/model"
                candidates=("$weights"/{config.json,v4_rnnt_*.onnx,v4_rnnt_e2e_vocab.txt})
            else
                weights="$cache/openramble"
                candidates=("$weights/openramble-voice-v5-Q8_0.gguf")
            fi
            for file in "${candidates[@]}"; do
                if [[ -f $file ]]; then files+=("$file"); fi
            done
            tar --transform="s|^$weights/|server/asr_service/weights/$VASYA_ASR_PROVIDER/|" \
                -cf - "${files[@]}" | docker build -f server/deploy/Dockerfile.models \
                --build-arg "ASR_PROVIDER=$VASYA_ASR_PROVIDER" -t "$image" -
        fi
        ;;
    *) echo "Выберите tinyasr, gigaam4 или openramble" >&2; exit 2 ;;
esac

container=$(docker run -d --rm --pull never --read-only --tmpfs /tmp:rw,noexec,nosuid,size=384m \
    --cap-drop ALL --security-opt no-new-privileges:true -p "127.0.0.1::$port" "$image")
api=
cleanup() {
    if [[ -n $api ]]; then
        kill "$api" 2>/dev/null || true
        wait "$api" || true
    fi
    docker stop -t 3 "$container" >/dev/null || true
}
trap cleanup EXIT
trap 'exit 130' INT TERM
address=$(docker port "$container" "$port/tcp")
if [[ $VASYA_ASR_PROVIDER == tinyasr ]]; then
    export VASYA_ASR_URL="ws://$address/asr"
else
    export VASYA_ASR_URL="http://$address"
fi
.venv/bin/python -m server.api.main &
api=$!
wait "$api"
