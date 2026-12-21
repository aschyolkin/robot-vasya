# Запуск через deploy.sh --vision. Приложение и сборка независимы от речи.
APP=vasya-vision
BASE=/mnt/data/apps/vasya/vision
[[ $NAS == 10.110.111.2 ]] || { log "Проверь LAN-адрес в vision.yaml и сертификате"; exit 1; }
STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/src/vision_service"
cp "$ROOT"/server/vision_service/*.py "$STAGE/src/vision_service/"
cp "$ROOT"/server/deploy/Dockerfile.vision "$STAGE/src/Dockerfile"
sh "$ROOT/server/deploy/vision-models.sh" "$STAGE/src/models"
TAG=$(cd "$STAGE/src" && find . -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum | cut -c1-12)
sed "s/@TAG@/$TAG/g" "$ROOT/server/deploy/vision.yaml" > "$STAGE/compose.yaml"
sed "s@/mnt/data/apps/vasya/vision/vision.env@/dev/null@g" "$STAGE/compose.yaml" | docker compose --env-file /dev/null -f - config --quiet
nas_sudo "install -d -o root -g root -m 0755 $BASE"
nas_sudo "install -d -o $NAS_USER -g $NAS_USER -m 0755 $BASE/src"
sshpass -f "$PW_FILE" rsync -a -e "ssh -o PubkeyAuthentication=no" "$STAGE/src/" "$NAS_USER@$NAS:$BASE/src/$TAG/"
log "зрение $TAG"
nas_sudo "docker build -q -t $APP:$TAG $BASE/src/$TAG"
nas_sudo "install -d -o root -g 3000 -m 0750 $BASE/keys"
if ! nas_sudo "sh -ec 'cd $BASE/keys && test -s key.pem && test -s cert.pem &&
    openssl verify -CAfile cert.pem -verify_ip $NAS cert.pem >/dev/null &&
    openssl x509 -in cert.pem -noout -checkend 86400 >/dev/null &&
    test \"\$(openssl pkey -in key.pem -pubout)\" = \"\$(openssl x509 -in cert.pem -pubkey -noout)\"'"; then
    nas_sudo "openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 825 -subj /CN=$NAS -addext subjectAltName=IP:$NAS -keyout $BASE/keys/key.pem -out $BASE/keys/cert.pem"
fi
nas_sudo "chown root:3000 $BASE/keys/key.pem $BASE/keys/cert.pem"
nas_sudo "chmod 0640 $BASE/keys/key.pem $BASE/keys/cert.pem"
nas_sudo "install -d -o 3000 -g 3000 -m 0700 $BASE/gallery"
nas_sudo "install -d -o root -g 3000 -m 0750 $BASE/control"
nas_sudo "install -o root -g 3000 -m 0640 $BASE/keys/cert.pem $BASE/control/cert.pem"
# Отдельный ключ чтения недоступен отправителю кадров.
nas_sudo "sh -ec 'umask 077
    test -s $BASE/control/key || openssl rand -out $BASE/control/key -hex 32
    chown root:3000 $BASE/control/key
    chmod 0640 $BASE/control/key'"
# В контейнере нет исходного токена устройства.
nas_sudo "python3 -c 'import hmac,os,pathlib
os.umask(0o077)
source = pathlib.Path(\"/mnt/data/apps/vasya/secrets/vasya.env\")
token, = [x.split(b\"=\",1)[1].strip() for x in source.read_bytes().splitlines() if x.startswith(b\"VASYA_AUTH_TOKEN=\")]
assert len(token)>=32
key = hmac.digest(token, b\"vasya-vision-v1\", \"sha256\").hex()
pathlib.Path(\"$BASE/vision.env\").write_text(\"VISION_KEY=\"+key+\"\\n\")
'"
if api GET "/app/id/$APP" | jq -e '.name' >/dev/null 2>&1; then
    jq -n --rawfile c "$STAGE/compose.yaml" '{custom_compose_config_string: $c}' > "$STAGE/req.json"
    job=$(api PUT "/app/id/$APP" "$STAGE/req.json")
else
    jq -n --arg n "$APP" --rawfile c "$STAGE/compose.yaml" \
        '{app_name: $n, custom_app: true, custom_compose_config_string: $c}' > "$STAGE/req.json"
    job=$(api POST "/app" "$STAGE/req.json")
fi
[[ $job =~ ^[0-9]+$ ]] || { log "Ошибка API TrueNAS"; exit 1; }
wait_job "$job"
nas_sudo "cat $BASE/keys/cert.pem" > "$STAGE/cert.pem"
openssl verify -CAfile "$STAGE/cert.pem" -verify_ip "$NAS" "$STAGE/cert.pem"
curl --cacert "$STAGE/cert.pem" --noproxy "$NAS" -fsS --retry-connrefused --retry 5 --retry-delay 2 \
    --max-time 5 "https://$NAS:30767/health/ready" >/dev/null
install -Dm644 "$STAGE/cert.pem" "${VISION_CERT_OUT:-$HOME/.config/vasya/vision.pem}"
log "Зрение установлено. Проверь WSS с сертификатом vision.pem"
