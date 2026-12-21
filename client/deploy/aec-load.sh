#!/usr/bin/env bash
# Подавление эха для Васи: модуль echo-cancel (WebRTC) в РАБОТАЮЩЕМ PipeWire пользователя. Узлы: vasya_mic,
# vasya_speaker. Модуль принадлежит процессу pw-cli и выгружается, когда тот завершается, поэтому pw-cli
# остаётся жить в фоне (остановить: ./aec-load.sh stop). Системные конфиги не меняются.
# НЕ запускать отдельный `pipewire -c ...`: второй демон перехватывает сокет и ломает весь звук.
set -euo pipefail
PIDFILE=${XDG_RUNTIME_DIR:-/tmp}/vasya-aec.pid
alive() { [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; }
if [ "${1:-}" = stop ]; then
    alive && kill "$(cat "$PIDFILE")" && echo "эхоподавление выгружено" || echo "не было загружено"
    rm -f "$PIDFILE"; exit 0
fi
if alive; then echo "эхоподавление уже загружено"; exit 0; fi
MOD='libpipewire-module-echo-cancel { library.name = aec/libspa-aec-webrtc monitor.mode = false audio.rate = 48000 audio.channels = 1 audio.position = [ MONO ] capture.props = { node.name = "vasya_aec_capture" node.passive = true } source.props = { node.name = "vasya_mic" node.description = "Vasya mic (no echo)" } sink.props = { node.name = "vasya_speaker" node.description = "Vasya speaker" } playback.props = { node.name = "vasya_aec_playback" node.passive = true } }'
setsid bash -c "{ echo 'load-module $MOD'; exec sleep infinity; } | pw-cli >/dev/null 2>&1" &
echo $! > "$PIDFILE"
for _ in $(seq 1 20); do
    sleep 0.5
    timeout 5 pw-link -o 2>/dev/null | grep -q "vasya_mic" && { echo "эхоподавление загружено"; exit 0; }
done
echo "эхоподавление не поднялось" >&2; exit 1
