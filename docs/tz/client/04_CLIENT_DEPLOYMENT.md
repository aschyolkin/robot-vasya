# Client, этап 4. Развёртывание на Armbian

## Цель

Запускать готовое лицо + ALSA/Opus + WebSocket client на S905 после
загрузки.

## Ограничения

-   ARM64, S905, 1 GB RAM.
-   Не устанавливать Docker, Chromium, Electron, STT/TTS модели.
-   Не запускать от root.
-   Не менять графические драйверы без необходимости.

## Диагностика

``` bash
uname -a
uname -m
cat /etc/os-release
free -h
df -h
arecord -l
aplay -l
ldconfig -p | grep opus
ls -l /dev/dri /dev/fb0 2>/dev/null
```

Проверить наличие libopus. Установить системный пакет только из
подходящего репозитория Armbian. Проверить Python binding на ARM64; если
binding несовместим, использовать ctypes/cffi wrapper вокруг libopus. Не
компилировать тяжёлые зависимости на S905 без необходимости.

## systemd

Создать `jarvis-client.service`: - отдельный непривилегированный user; -
необходимые группы audio/video/render только по факту; -
WorkingDirectory; - ExecStart из venv; - Restart=on-failure; -
RestartSec; - SIGTERM cleanup; - journald logs с ограничением.

Графический запуск зависит от существующего face engine. Не угадывать
DISPLAY, WAYLAND_DISPLAY или SDL_VIDEODRIVER. Если DRM/KMS ---
документировать TTY/device permissions. Если X11/Wayland --- запускать
после сессии.

## Конфигурация

``` yaml
server:
  websocket_url: wss://jarvis.lan/ws/device/jarvis-01
  device_id: jarvis-01
  client_id: "<persistent-uuid>"

audio:
  capture_device: default
  playback_device: default
  uplink_sample_rate: 16000
  downlink_sample_rate: 24000
  frame_duration_ms: 60
```

Токен хранить в EnvironmentFile с правами 0600. API key DeepSeek не
должен присутствовать на клиенте.

## Тестирование

-   boot/reboot;
-   reconnect после рестарта сервера;
-   ALSA unplug/replug;
-   длительная передача аудио;
-   stop/restart systemd;
-   отсутствие зависших процессов;
-   RSS/FPS 30 минут.

## Критерии приёмки

-   Client запускается после boot.
-   Лицо не меняет дизайн и не зависает.
-   WebSocket reconnect работает.
-   Audio I/O стабилен.
-   Нет локальных STT/TTS моделей и DeepSeek key.
