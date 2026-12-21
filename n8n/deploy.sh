#!/usr/bin/env bash
# Импорт флоу Васи в n8n на TrueNAS (каталожное приложение n8n 2.47, контейнер ix-n8n-n8n-1).
#
#   NAS_PASSWORD_FILE=~/.config/vasya/nas.pw N8N_TOKEN_FILE=~/.config/vasya/n8n.token n8n/deploy.sh
#
# 1. credential «Vasya — webhook token» (Header Auth: Authorization: Bearer <токен>) — id VasyaWebhookAuth;
#    файл с токеном создаётся во временном каталоге контейнера и удаляется сразу после импорта;
# 2. флоу из n8n/exports/ (id vasya*, перезаписываются только они) + publish:workflow;
# 3. перезапуск контейнера n8n (CLI меняет БД, n8n подхватывает публикацию только после рестарта).
# Остальные флоу и credentials n8n не читаются и не меняются.
set -euo pipefail

NAS=${NAS:-10.110.111.2}
NAS_USER=${NAS_USER:-truenas_admin}
C=ix-n8n-n8n-1
ROOT=$(cd "$(dirname "$0")" && pwd)
PW_FILE=${NAS_PASSWORD_FILE:?укажи NAS_PASSWORD_FILE}
TOKEN_FILE=${N8N_TOKEN_FILE:?укажи N8N_TOKEN_FILE — тот же токен, что VASYA_N8N_TOKEN сервера}
token=$(head -c 256 "$TOKEN_FILE" | tr -d '\r\n ')
[[ $token =~ ^[A-Za-z0-9]{32,}$ ]] || { echo "N8N_TOKEN_FILE: нужен токен [A-Za-z0-9]{32,}" >&2; exit 1; }

log() { echo "[n8n] $*" >&2; }
nas_ssh() { sshpass -f "$PW_FILE" ssh -o PubkeyAuthentication=no "$NAS_USER@$NAS" "$@"; }
# содержимое stdin -> файл в контейнере (через sudo; пароль sudo — первой строкой)
to_container() { { cat "$PW_FILE"; echo; cat; } | nas_ssh "sudo -S -p '' docker exec -i $C sh -c 'umask 077; cat > $1'"; }
in_container() { { cat "$PW_FILE"; echo; } | nas_ssh "sudo -S -p '' docker exec $C $*"; }

python3 "$ROOT/build_workflows.py" >/dev/null
TMP=/tmp/vasya-import
in_container "sh -c 'rm -rf $TMP && mkdir -m 700 $TMP'"

jq -n --arg v "Bearer $token" '[{id: "VasyaWebhookAuth", name: "Vasya — webhook token",
    type: "httpHeaderAuth", data: {name: "Authorization", value: $v}}]' | to_container "$TMP/cred.json"
for f in "$ROOT"/exports/*.json; do to_container "$TMP/$(basename "$f")" < "$f"; done

log "импорт credential и флоу"
in_container "n8n import:credentials --input=$TMP/cred.json" >&2
in_container "sh -c 'rm -f $TMP/cred.json'"
for f in "$ROOT"/exports/*.json; do
    in_container "n8n import:workflow --input=$TMP/$(basename "$f")" >&2
    id=$(jq -r .id "$f")
    in_container "n8n publish:workflow --id=$id" >&2
done
in_container "rm -rf $TMP"

log "перезапуск n8n"
{ cat "$PW_FILE"; echo; } | nas_ssh "sudo -S -p '' docker restart $C" >/dev/null
for _ in $(seq 1 60); do
    code=$(curl -s -o /dev/null -w '%{http_code}' -X POST "http://$NAS:30109/webhook/vasya-ping" \
        -H 'Content-Type: application/json' -d '{}' || true)
    [ "$code" = 403 ] || [ "$code" = 401 ] && { log "готово: webhook vasya-ping отвечает (без токена — $code)"; exit 0; }
    sleep 2
done
log "webhook vasya-ping не поднялся (последний код $code)"; exit 1
