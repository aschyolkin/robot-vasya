#!/bin/sh
# Установка автозапуска клиента «Васи» на приставке (ТЗ client/04). Запуск от root:
#
#   ssh root@<приставка> 'sh /home/andrey/robot/client/deploy/install.sh' < device.token
#   ssh root@<приставка> 'sh /home/andrey/robot/client/deploy/install.sh --start'
#
# Токен (если /etc/vasya/device.token ещё нет) читается со stdin — в аргументы/историю он не попадает.
# Существующие client.env и device.token не перезаписываются. Юнит при изменении — бэкап *.bak-<время> + diff.
set -eu

DEPLOY=$(cd "$(dirname "$0")" && pwd)
UNIT=/etc/systemd/system/vasya-client.service
CONF=/etc/vasya
USER_NAME=andrey
START=no
[ "${1:-}" = "--start" ] && START=yes

die() { echo "ошибка: $*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "нужен root"
id "$USER_NAME" >/dev/null 2>&1 || die "нет пользователя $USER_NAME"
id -nG "$USER_NAME" | tr ' ' '\n' | grep -qx video || die "$USER_NAME не в группе video (нужно для /dev/dri)"
[ -e /dev/dri/card0 ] || die "нет /dev/dri/card0"
for mod in pygame websockets; do
    python3 -c "import $mod" 2>/dev/null || die "нет python3-$mod (apt install --no-install-recommends python3-$mod)"
done
ldconfig -p | grep -q 'libopus\.so\.0' || die "нет libopus0"
[ -f "/home/$USER_NAME/robot/client/src/main.py" ] || die "нет /home/$USER_NAME/robot/client (сначала rsync)"

install -d -m 0700 -o root -g root "$CONF"
if [ ! -f "$CONF/client.env" ]; then
    install -m 0600 -o root -g root "$DEPLOY/client.env.example" "$CONF/client.env"
    echo "создан $CONF/client.env — проверьте VASYA_SERVER_URL"
fi
if [ ! -s "$CONF/device.token" ]; then
    [ -t 0 ] && die "нет $CONF/device.token: передайте токен на stdin"
    umask 077
    head -c 4096 | tr -d '\r\n' > "$CONF/device.token.new"
    [ -s "$CONF/device.token.new" ] || { rm -f "$CONF/device.token.new"; die "пустой токен на stdin"; }
    mv "$CONF/device.token.new" "$CONF/device.token"
    echo "сохранён $CONF/device.token (root 0600)"
fi
chown root:root "$CONF/client.env" "$CONF/device.token"
chmod 0600 "$CONF/client.env" "$CONF/device.token"

if [ -f "$UNIT" ] && ! cmp -s "$DEPLOY/vasya-client.service" "$UNIT"; then
    cp -p "$UNIT" "$UNIT.bak-$(date +%Y%m%d-%H%M%S)"
    diff -u "$UNIT" "$DEPLOY/vasya-client.service" || true
fi
install -m 0644 -o root -g root "$DEPLOY/vasya-client.service" "$UNIT"
systemd-analyze verify "$UNIT"
systemctl daemon-reload
systemctl enable vasya-client.service
if [ "$START" = yes ]; then
    systemctl restart vasya-client.service
    sleep 3
    systemctl --no-pager --lines=10 status vasya-client.service || true
fi
echo "готово: systemctl status vasya-client; journalctl -u vasya-client -f"
