#!/usr/bin/env bash
# Деплой сервера «Васи» приложением TrueNAS (ТЗ server/08). Запускать на ПК из любого каталога.
#
#   NAS_PASSWORD_FILE=~/.config/vasya/nas.pw server/deploy/deploy.sh               # собрать и обновить
#   NAS_PASSWORD_FILE=... [DEEPSEEK_KEY_FILE=файл-с-ключом] [DB_PASSWORD_FILE=файл] [N8N_TOKEN_FILE=файл] \
#       server/deploy/deploy.sh --init-secrets < device.token
# БД — каталожное приложение TrueNAS «vasya-db» (postgres, пользователь/база vasya, порт не публикуется);
# DB_PASSWORD_FILE — его пароль, в секреты попадает DSN к контейнеру ix-vasya-db-postgres-1.
#
# Что делает:
#   1. rsync protocol/ и server/ (без тестов, бэкапов, .env) -> /mnt/data/apps/vasya/src на NAS;
#   2. модель Silero (один раз, sha256) и docker build на NAS -> vasya-server/vasya-tts:<хеш>;
#   3. создаёт или обновляет Custom App «vasya» через API TrueNAS (compose.yaml с этим тегом);
#   4. ждёт healthcheck.
# Пароль truenas_admin — из файла NAS_PASSWORD_FILE (0600), не из аргументов: их видно в ps.
set -euo pipefail

NAS=${NAS:-10.110.111.2}
NAS_USER=${NAS_USER:-truenas_admin}
APP=vasya
BASE=/mnt/data/apps/vasya
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
PW_FILE=${NAS_PASSWORD_FILE:?укажи NAS_PASSWORD_FILE — файл с паролем $NAS_USER (chmod 600)}
[ -r "$PW_FILE" ] || { echo "нет файла $PW_FILE" >&2; exit 1; }

log() { echo "[deploy] $*" >&2; }
nas_ssh() { sshpass -f "$PW_FILE" ssh -o PubkeyAuthentication=no -o BatchMode=no "$NAS_USER@$NAS" "$@"; }
# sudo на NAS: пароль идёт в stdin удалённого sudo, не в командную строку
nas_sudo() { { cat "$PW_FILE"; echo; } | nas_ssh "sudo -S -p '' $*"; }
api() {   # api METHOD PATH [JSON-файл]
    local method=$1 path=$2 body=${3:-}
    { printf 'user = "%s:%s"\n' "$NAS_USER" "$(cat "$PW_FILE")"; } |
        curl -sSk -K - -X "$method" -H 'Content-Type: application/json' \
            ${body:+--data-binary @"$body"} "https://$NAS/api/v2.0$path"
}
wait_job() {
    local id=$1 state
    for _ in $(seq 1 180); do
        state=$(api GET "/core/get_jobs?id=$id" | jq -r '.[0].state')
        case $state in
            SUCCESS) return 0 ;;
            FAILED|ABORTED) api GET "/core/get_jobs?id=$id" | jq -r '.[0].error' >&2; return 1 ;;
        esac
        sleep 2
    done
    log "задание $id не завершилось за 6 минут"; return 1
}

if [[ ${1:-} == --vision ]]; then
    source "$ROOT/server/deploy/vision.sh"
    exit 0
fi

if [ "${1:-}" = "--init-secrets" ]; then
    # токен устройства — со stdin (тот же, что /etc/vasya/device.token на приставке)
    token=$(head -c 4096 | tr -d '\r\n')
    [ ${#token} -ge 32 ] || { log "токен короче 32 символов"; exit 1; }
    nas_sudo "install -d -o root -g root -m 0700 $BASE/secrets"
    if nas_sudo "test -e $BASE/secrets/vasya.env"; then
        nas_sudo "cp -p $BASE/secrets/vasya.env $BASE/secrets/vasya.env.bak-$(date +%Y%m%d-%H%M%S)"
    fi
    # содержимое — через stdin sudo tee (после строки пароля), в аргументы не попадает
    ds=""
    if [ -n "${DEEPSEEK_KEY_FILE:-}" ]; then
        ds=$(head -c 512 "$DEEPSEEK_KEY_FILE" | tr -d '\r\n ')
        [[ $ds =~ ^sk-[A-Za-z0-9]{20,}$ ]] || { log "DEEPSEEK_KEY_FILE: не похоже на ключ DeepSeek"; exit 1; }
    fi
    n8=""
    if [ -n "${N8N_TOKEN_FILE:-}" ]; then
        n8=$(head -c 256 "$N8N_TOKEN_FILE" | tr -d '\r\n ')
        [[ $n8 =~ ^[A-Za-z0-9]{32,}$ ]] || { log "N8N_TOKEN_FILE: нужен токен [A-Za-z0-9]{32,}"; exit 1; }
    fi
    db=""
    if [ -n "${DB_PASSWORD_FILE:-}" ]; then
        db=$(head -c 256 "$DB_PASSWORD_FILE" | tr -d '\r\n ')
        [[ $db =~ ^[A-Za-z0-9]{16,}$ ]] || { log "DB_PASSWORD_FILE: нужен пароль [A-Za-z0-9]{16,}"; exit 1; }
    fi
    { cat "$PW_FILE"; echo; printf '# секреты сервера «Васи» (root 0600)\nVASYA_AUTH_TOKEN=%s\n' "$token"
      if [ -n "$ds" ]; then printf 'DEEPSEEK_API_KEY=%s\n' "$ds"; fi
      if [ -n "$n8" ]; then printf 'VASYA_N8N_TOKEN=%s\n' "$n8"; fi
      if [ -n "$db" ]; then printf 'VASYA_DB_DSN=postgresql://vasya:%s@ix-vasya-db-postgres-1:5432/vasya\n' "$db"; fi; } |
        nas_ssh "sudo -S -p '' sh -c 'umask 077; cat > $BASE/secrets/vasya.env'"
    log "секреты записаны: $BASE/secrets/vasya.env"
    exit 0
fi

provider=${VASYA_ASR_PROVIDER:-$(<"$ROOT/server/deploy/asr-provider")}
"$ROOT/server/deploy/render-asr.sh" "$provider" check >/dev/null
log "распознавание: $provider"
# Сверяем только выбранные модели до изменения приложения. Файл features.so
# исполняется внутри API, его контрольная сумма зависит от архитектуры.
manifest=$(awk -v wake="${VASYA_WAKE_MODE:-off}" -v eou="${VASYA_EOU_ENABLED:-false}" \
    -v tts="${VASYA_TTS_ENGINE:-silero}" '
    BEGIN { ge = (wake == "shadow" || wake == "gigaedge") }
    /\/features\.so$/ && (ge || eou == "true")
    /\/eou\.onnx$/ && eou == "true"
    /\/(head\.npz|hotword\.tflite)$/ && ge
    /\/vasya\.onnx$/ && (wake == "shadow" || wake == "livekit")
    $2 ~ /^gigaedge\/tts\// && tts == "gigaedge"
' "$ROOT/server/deploy/edge.sha256")
if [[ -n $manifest ]]; then
    printf '%s\n' "$manifest" | nas_ssh "cd $BASE/models && sha256sum --quiet -c -" || {
        log "Проверьте файлы в $BASE/models по server/deploy/edge.sha256"; exit 1;
    }
fi
if [[ ${VASYA_TTS_RUACCENT:-false} == true ]]; then
    nas_ssh "cd $BASE/models && sha256sum --quiet -c -" < "$ROOT/server/deploy/ruaccent.sha256" || {
        log "Проверьте файлы RUAccent в $BASE/models/ruaccent-v1"; exit 1;
    }
fi
if [[ $provider == tinyasr ]]; then
    # Используем только локальный образ. Не меняем теги и контейнеры других приложений.
    tiny_image=$(awk '/^  vasya-tinyasr:$/ {found=1; next} found && $1 == "image:" {print $2; exit}' "$ROOT/server/deploy/compose.yaml")
    [[ $tiny_image =~ ^shepni-tinyasr:[a-zA-Z0-9._-]+$ ]] || { log "не задан локальный образ TinyASR"; exit 1; }
    nas_sudo "docker image inspect $tiny_image >/dev/null" || { log "на NAS нет образа $tiny_image"; exit 1; }
fi

# 1. исходники
STAGE=$(mktemp -d); trap 'rm -rf "$STAGE"' EXIT
rsync -a --prune-empty-dirs \
    --exclude 'server/bench/.local-asr/' --exclude '.venv' --exclude '__pycache__' --exclude '*.bak-*' --exclude '.env' --exclude 'tests/' \
    --include '*/' --include 'protocol/*.py' --include 'server/**.py' --include 'server/prompts/*.md' \
    --include 'server/requirements.txt' --include 'server/deploy/Dockerfile*' --exclude '*' \
    "$ROOT/" "$STAGE/"
TAG=$(cd "$STAGE" && find . -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum | cut -c1-12)
log "образ vasya-server:$TAG"
nas_sudo "install -d -o $NAS_USER -g $NAS_USER -m 0755 $BASE/src"
sshpass -f "$PW_FILE" rsync -a --delete -e "ssh -o PubkeyAuthentication=no" "$STAGE/" "$NAS_USER@$NAS:$BASE/src/"

# 2. модель TTS (Silero v5_6_ru, CC BY-NC-SA 4.0 — проект личный): скачать один раз, сверить sha256
SILERO_URL=https://models.silero.ai/models/tts/ru/v5_6_ru.pt
SILERO_SHA=04cc9b1d08ce38bcaa9d02c488d80d3e6806d17f7eaa7c95982f36a3cbf50b2e
M=$BASE/models/silero/v5_6_ru.pt
if ! nas_sudo "sh -c 'echo $SILERO_SHA\ \ $M | sha256sum -c --status'"; then
    log "скачиваю модель Silero"
    nas_sudo "sh -c 'install -d -m 0755 $BASE/models/silero && curl -sSfL -o $M.tmp $SILERO_URL \
        && echo $SILERO_SHA\ \ $M.tmp | sha256sum -c --status && mv $M.tmp $M && chmod 0644 $M'"
fi

# 2в. модель VAD (Silero VAD для sherpa-onnx, MIT, 0,6 МБ): режим «без кнопки» (server/04)
VAD_URL=https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx
VAD_SHA=9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6
V=$BASE/models/vad/silero_vad.onnx
if ! nas_sudo "sh -c 'echo $VAD_SHA\ \ $V | sha256sum -c --status'"; then
    log "скачиваю модель Silero VAD"
    nas_sudo "sh -c 'install -d -m 0755 $BASE/models/vad && curl -sSfL -o $V.tmp $VAD_URL \
        && echo $VAD_SHA\ \ $V.tmp | sha256sum -c --status && mv $V.tmp $V && chmod 0644 $V'"
fi

# 2г. модель отпечатка голоса (3D-Speaker ERes2Net, sherpa-onnx, 40 МБ): диалог только с тем, кто позвал (server/04)
SPK_URL=https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx
SPK_SHA=1a331345f04805badbb495c775a6ddffcdd1a732567d5ec8b3d5749e3c7a5e4b
K=$BASE/models/speaker/3dspeaker_eres2net_base.onnx
if ! nas_sudo "sh -c 'echo $SPK_SHA\ \ $K | sha256sum -c --status'"; then
    log "скачиваю модель голосового отпечатка (~40 МБ)"
    nas_sudo "sh -c 'install -d -m 0755 $BASE/models/speaker && curl -sSfL -o $K.tmp $SPK_URL \
        && echo $SPK_SHA\ \ $K.tmp | sha256sum -c --status && mv $K.tmp $K && chmod 0644 $K'"
fi

# 3. сборка (кэш слоёв docker: при неизменных зависимостях — секунды)
for spec in "vasya-server:Dockerfile" "vasya-tts:Dockerfile.tts"; do
    image=${spec%%:*}; file=${spec#*:}
    if nas_sudo "docker image inspect $image:$TAG >/dev/null 2>&1"; then
        log "образ $image уже собран"
    else
        log "собираю $image:$TAG"
        nas_sudo "docker build -q -f $BASE/src/server/deploy/$file -t $image:$TAG $BASE/src" >&2
    fi
done

if [[ $provider != tinyasr ]]; then
    image="vasya-$provider:$TAG"
    if ! nas_sudo "docker image inspect $image >/dev/null 2>&1"; then
        log "собираю $image"
        nas_sudo "docker build -q --build-arg ASR_PROVIDER=$provider -f $BASE/src/server/deploy/Dockerfile.models -t $image $BASE/src" >&2
    fi
fi

# 4. приложение
"$ROOT/server/deploy/render-asr.sh" "$provider" "$TAG" > "$STAGE/compose.yaml"
if api GET "/app/id/$APP" | jq -e '.name' >/dev/null 2>&1; then
    jq -n --rawfile c "$STAGE/compose.yaml" '{custom_compose_config_string: $c}' > "$STAGE/req.json"
    job=$(api PUT "/app/id/$APP" "$STAGE/req.json")
    log "обновляю приложение (задание $job)"
else
    jq -n --arg n "$APP" --rawfile c "$STAGE/compose.yaml" \
        '{app_name: $n, custom_app: true, custom_compose_config_string: $c}' > "$STAGE/req.json"
    job=$(api POST "/app" "$STAGE/req.json")
    log "создаю приложение (задание $job)"
fi
[[ $job =~ ^[0-9]+$ ]] || { log "API: $job"; exit 1; }
wait_job "$job"

# 5. healthcheck (api ready = все провайдеры готовы, в т.ч. TTS — модель грузится до минуты)
for _ in $(seq 1 60); do
    if curl -sf "http://$NAS:30766/health/ready" >/dev/null; then
        if [[ ${VASYA_TTS_RUACCENT:-false} == true ]]; then
            nas_sudo "docker exec ix-$APP-tts-1 python -c 'from urllib.request import urlopen; print(urlopen(\"http://127.0.0.1:8001/health/ready\", timeout=4).read().decode())'" \
                | jq -e '.ruaccent == true and .accent_errors == 0' >/dev/null || {
                log "Синтез доступен, но активация RUAccent не подтверждена"; exit 1;
            }
        fi
        log "готово: ws://$NAS:30766/xiaozhi/v1/ ($(curl -s "http://$NAS:30766/health/ready"))"
        exit 0
    fi
    sleep 2
done
log "health/ready не отвечает: $(curl -s "http://$NAS:30766/health/ready" || true)"
exit 1
