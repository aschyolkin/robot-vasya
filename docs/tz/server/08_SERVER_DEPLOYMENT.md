# Server, этап 8. Docker Compose, AMD GPU и эксплуатация

## Цель

Развернуть FastAPI, ASR, TTS, PostgreSQL и n8n на домашнем Linux сервере
с 16 GB RAM. CPU inference обязателен; AMD GPU ускорение опционально.

## Диагностика

Перед выбором образов:

``` bash
uname -a
uname -m
cat /etc/os-release
lscpu
free -h
df -h
lspci -nnk | grep -A3 -Ei 'VGA|3D|Display'
vulkaninfo --summary
rocminfo | grep -E 'Name:|gfx' | head -40
docker --version
docker compose version
```

Некоторые команды могут отсутствовать. Не предполагать, что ROCm
поддерживает эту GPU.

## Рекомендуемые сервисы

-   `jarvis-api` --- FastAPI;
-   `jarvis-asr` --- выбранный ASR backend;
-   `jarvis-tts` --- выбранный TTS backend;
-   `jarvis-postgres` --- две базы/user: jarvis и n8n;
-   `jarvis-n8n` --- workflows.

VAD может работать внутри FastAPI или ASR service. Не добавлять
отдельный контейнер, если нет необходимости.

Не добавлять Redis, Prometheus, Grafana, MinIO и queue mode n8n в MVP.

## ASR deployment

-   Whisper.cpp CPU baseline.
-   Проверить Vulkan на host; если доступен, собрать whisper.cpp с
    Vulkan и проверить реальное GPU usage.
-   ROCm/HIP только если точная GPU `gfx` поддержана текущим ROCm.
-   Не выбирать image tag или `AMDGPU_TARGETS` наугад.
-   Sherpa-ONNX CPU как альтернативный provider.
-   Ограничить параллельные jobs (default 1).

## TTS deployment

Silero может быть Python worker/service. Piper может быть HTTP service
или worker. Выбранный provider изолировать от FastAPI через адаптер/HTTP
или process boundary.

Не использовать `latest` в production. Фиксировать проверенные versions.

## Docker network

-   internal network между API, ASR, TTS, PostgreSQL, n8n;
-   публиковать наружу только reverse proxy/API, если нужно;
-   PostgreSQL, ASR и TTS не публиковать в LAN без причины;
-   n8n UI ограничить LAN/VPN;
-   WSS для WebSocket вне доверенной сети;
-   firewall deny-by-default.

## PostgreSQL

-   persistent volume;
-   отдельные databases/users для Jarvis и n8n;
-   backup/restore;
-   healthcheck;
-   пароли через secrets;
-   не публиковать DB port наружу.

## Secrets

-   `.env` не коммитить;
-   DeepSeek key, device token, n8n auth token, DB passwords ---
    отдельные secrets;
-   права доступа ограничить;
-   не выводить секреты в logs/diagnostics.

## Resource control

16 GB RAM --- общий бюджет, не гарантия, что любая модель и параллельная
обработка будут комфортны.

Измерить RSS каждого сервиса. Ограничить: - ASR concurrency; - max audio
duration; - max response length; - TTS concurrency; - WS connections; -
PCM queue duration; - temporary audio size.

Оставить запас памяти для ОС и NAS задач.

## Monitoring

Healthchecks: - API live/ready; - ASR ready; - TTS ready; - PostgreSQL
ready; - n8n ready.

Логи не должны содержать raw audio, API keys или полные private
transcripts.

## Backup

-   PostgreSQL backup по расписанию;
-   сохранить model volumes;
-   документировать restore;
-   хранить compose config и version pins;
-   не включать secrets в backup exports без шифрования.

## Критерии приёмки

-   CPU STT/TTS работает.
-   GPU включается только после подтверждения.
-   Compose up/down без потери данных.
-   Healthchecks корректны.
-   n8n/DB/ASR/TTS закрыты от ненужного доступа.
-   Backup/restore протестированы.
