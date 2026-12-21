# Сквозные критерии приёмки JARVIS

## 1. Протокол и клиент

-   [ ] Client подключается к FastAPI по WebSocket.
-   [ ] Bearer token проверяется до обработки аудио.
-   [ ] Protocol-Version=1 согласован.
-   [ ] Client hello / server hello проходят.
-   [ ] `session_id` проверяется в последующих сообщениях.
-   [ ] Uplink binary frames --- raw Opus v1 packets.
-   [ ] Downlink binary frames декодируются.
-   [ ] listen start/stop работает.
-   [ ] stt/llm/tts события управляют лицом.
-   [ ] abort останавливает воспроизведение и текущую безопасную задачу.
-   [ ] Reconnect не повторяет старые tool calls.
-   [ ] Неизвестные JSON events не ломают процесс.

## 2. Лицо

-   [ ] Визуальный дизайн не изменён.
-   [ ] IDLE/LISTENING/THINKING/SPEAKING/ERROR/OFFLINE отображаются.
-   [ ] Эмоции отображаются.
-   [ ] Субтитры появляются/исчезают.
-   [ ] Рот синхронизирован с уровнем аудио.
-   [ ] UI не блокируется сетью и аудио.
-   [ ] 25--30 FPS целевой режим, 15 FPS допустимый fallback.

## 3. Аудио

-   [ ] USB microphone определяется ALSA.
-   [ ] Запись тестового WAV работает.
-   [ ] Opus encode/decode roundtrip проходит.
-   [ ] Uplink 16 kHz mono.
-   [ ] Downlink 24 kHz mono.
-   [ ] Frame duration согласована.
-   [ ] Во время SPEAKING микрофон не отправляет self-audio в ASR.
-   [ ] Нет неограниченных audio queues.
-   [ ] Отключение USB устройства обрабатывается без reboot.

## 4. ASR

-   [ ] Проведён benchmark Whisper.cpp и Sherpa-ONNX кандидатов.
-   [ ] Выбранная модель документирована.
-   [ ] Точность измерена на собственном русском наборе.
-   [ ] Latency и real-time factor измерены.
-   [ ] Peak RAM/CPU/GPU измерены.
-   [ ] CPU fallback работает.
-   [ ] Пустая/повреждённая запись обрабатывается.
-   [ ] Timeout и cancellation работают.

## 5. TTS

-   [ ] Silero и Piper сравнивались на одном наборе фраз.
-   [ ] Выбранный русский голос прослушан через реальный динамик.
-   [ ] Лицензия выбранной модели задокументирована.
-   [ ] TTS выдаёт корректные PCM/WAV chunks.
-   [ ] Opus downlink работает.
-   [ ] Можно прервать TTS.
-   [ ] Нет постоянных временных файлов.

## 6. DeepSeek и диалог

-   [ ] API key хранится только на сервере.
-   [ ] Ошибки 401/429/5xx/timeout обрабатываются.
-   [ ] Ответ и эмоция валидируются.
-   [ ] История ограничена.
-   [ ] Tool calls не выполняются без allowlist.
-   [ ] Сетевой сбой не завершает voice session manager.

## 7. MCP и n8n

-   [ ] MCP initialize/tools/list/tools/call проходят для объявленных
    device tools.
-   [ ] Неизвестный tool отклоняется.
-   [ ] n8n webhooks аутентифицированы.
-   [ ] FastAPI использует fixed webhook registry.
-   [ ] n8n не получает аудио.
-   [ ] LLM не может отправить shell command или произвольный URL.
-   [ ] Побочные действия требуют confirmation.

## 8. Privacy and security

-   [ ] Raw audio не сохраняется.
-   [ ] API keys отсутствуют в logs/DB/client.
-   [ ] Device token не передаётся в query string.
-   [ ] n8n/PostgreSQL/ASR/TTS не опубликованы в интернет.
-   [ ] Wake mode имеет mute/indicator.
-   [ ] Retention и memory controls документированы.

## 9. Нагрузочные испытания

На сервере: - \[ \] 30 минут idle. - \[ \] 20 последовательных голосовых
запросов. - \[ \] 10 длинных TTS ответов. - \[ \] ASR/TTS peak RSS
измерен. - \[ \] CPU/GPU utilization измерен. - \[ \] OOM не
наблюдается. - \[ \] Сервисы перезапускаются после отказа.

На S905: - \[ \] 30 минут непрерывного UI. - \[ \] 20 voice
interactions. - \[ \] WebSocket reconnect. - \[ \] USB unplug/replug. -
\[ \] RAM не растёт непрерывно. - \[ \] Нет зависших arecord/aplay
processes.

## 10. Release readiness

-   [ ] Версии Python/packages/containers зафиксированы.
-   [ ] Docker Compose запускается.
-   [ ] systemd client service запускается.
-   [ ] PostgreSQL backup/restore проверены.
-   [ ] README описывает установку, обновление, rollback и
    troubleshooting.
-   [ ] Все hardware-only checks отмечены отдельно от unit tests.
