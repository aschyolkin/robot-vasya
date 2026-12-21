#!/usr/bin/env bash
# Профиль TrueNAS с GigaAM и локальными моделями этапа 24.
set -euo pipefail
export VASYA_ASR_PROVIDER=${VASYA_ASR_PROVIDER:-gigaam4}
export VASYA_WAKE_MODE=${VASYA_WAKE_MODE:-shadow}
export VASYA_EOU_ENABLED=${VASYA_EOU_ENABLED:-true}
export VASYA_TTS_ENGINE=${VASYA_TTS_ENGINE:-silero}
export VASYA_TTS_GIGAEDGE_VOICE=${VASYA_TTS_GIGAEDGE_VOICE:-voice_2}
export VASYA_TTS_RUACCENT=${VASYA_TTS_RUACCENT:-true}
exec "$(dirname "$0")/deploy.sh" "$@"
