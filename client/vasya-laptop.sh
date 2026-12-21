#!/usr/bin/env bash
# Вася на ноутбуке: лицо в окне, микрофон/динамик через PipeWire с подавлением эха, режим без кнопки.
# Без аргументов — с перебиванием; ./vasya-laptop.sh --no-barge — без него.
set -euo pipefail
cd "$(dirname "$0")"
./deploy/aec-load.sh
barge=--barge-in
[ "${1:-}" = "--no-barge" ] && barge=
# усиление микрофона: MIC_GAIN=3 ./vasya-laptop.sh (по умолчанию 2.5)
exec ../.venv/bin/python src/main.py --mic-gain "${MIC_GAIN:-2.5}" --server ws://10.110.111.2:30766/xiaozhi/v1/ \
    --display sdl --windowed --no-mcp \
    --mic pipewire:vasya_mic --speaker pipewire:vasya_speaker --hands-free $barge
