# JARVIS --- общие инструкции для Claude Code

## Цель проекта

Создать русскоязычного голосового ассистента с собственным FastAPI
backend. Использовать идеи и совместимый поднабор протокола XiaoZhi, но
НЕ использовать XiaoZhi Server как runtime dependency.

Система состоит из: - `client`: мини-ПК Amlogic S905, Armbian ARM64, 1
ГБ RAM, 13-дюймовый экран, готовое лицо, USB-микрофон, динамик; -
`server`: домашний Linux/NAS, 16 ГБ RAM, AMD GPU (точная модель и CPU
неизвестны); - `n8n`: автоматизация и внешние интеграции; -
`DeepSeek API`: облачная LLM.

## Зафиксированные решения

-   Backend: собственный FastAPI.
-   Протокол: XiaoZhi-inspired/compatible subset, WebSocket Protocol v1,
    JSON control messages + binary Opus frames.
-   Uplink: Opus, mono, 16 kHz.
-   Downlink: Opus, mono, 24 kHz (проверить декодирование/ресемплинг на
    клиенте).
-   Начальный frame duration: 60 ms для совместимости с типичной
    конфигурацией XiaoZhi; сделать параметром и испытать 20/40 ms при
    необходимости.
-   STT: адаптер с benchmark Whisper.cpp и Sherpa-ONNX. Не объявлять
    победителя без теста на русском.
-   TTS: адаптер с benchmark Silero TTS v5_6_ru и Piper. Учитывать
    лицензии моделей/голосов.
-   VAD: Silero VAD или VAD из Sherpa/Whisper --- выбрать один после
    теста.
-   Wake word: серверный Vosk как первый кандидат; выключен до
    завершения ручного голосового MVP.
-   LLM: DeepSeek API через httpx.
-   Tools: внутренний Tool Registry + MCP JSON-RPC 2.0 для device tools;
    n8n webhooks для автоматизаций.
-   Storage: PostgreSQL. Отдельные базы/пользователи для Jarvis и n8n.
-   Deployment: Docker Compose на сервере; systemd на S905.
-   Redis не добавлять в MVP.

## Ограничения

1.  Готовое лицо уже разработано. Не менять дизайн и не переписывать
    его.
2.  На S905 не запускать STT/TTS/LLM, Docker, Chromium или Electron.
3.  На S905 оставить только UI, ALSA, Opus codec, WebSocket client и
    локальную диагностику.
4.  Не отправлять аудио в DeepSeek или n8n.
5.  Не сохранять raw audio и полные транскрипты по умолчанию.
6.  Не выполнять shell-команды, сформированные LLM.
7.  Не разрешать LLM выбирать произвольный URL или webhook.
8.  Не открывать n8n, PostgreSQL, Whisper или TTS endpoints в интернет.
9.  Не предполагать модель AMD GPU и поддержку ROCm.
10. CPU inference должен оставаться рабочим fallback.
11. Не загружать несколько ASR/TTS моделей одновременно в production без
    измерений.
12. Не включать wake word до успешного ручного голосового цикла.
13. Не реализовывать XiaoZhi binary protocol v2/v3 в первом релизе.
14. Не утверждать полную совместимость со всеми XiaoZhi ESP32 firmware.
    Реализовать и документировать только проверенный поднабор.

## Структура проекта

``` text
jarvis/
├── CLAUDE.md
├── README.md
├── architecture/
│   └── ARCHITECTURE.md
├── protocol/
│   └── XIAOZHI_COMPATIBILITY.md
├── client/
│   ├── README.md
│   ├── src/
│   ├── tests/
│   └── systemd/
├── server/
│   ├── api/
│   ├── core/
│   ├── services/
│   ├── providers/
│   ├── integrations/
│   ├── storage/
│   ├── tests/
│   └── deploy/
├── n8n/
│   ├── README.md
│   ├── workflow-specs/
│   └── exports/
└── tests/
    ├── protocol/
    ├── fixtures/
    └── acceptance/
```

Сохранить существующий код лица в текущем расположении. Не переносить
файлы ради совпадения со схемой.

## Порядок разработки

Выполнять документы по одному: 1. `architecture/ARCHITECTURE.md` 2.
`protocol/XIAOZHI_COMPATIBILITY.md` 3. `client/01_FACE_ADAPTER.md` 4.
`client/02_AUDIO_OPUS.md` 5. `server/01_FASTAPI_CORE.md` 6.
`server/02_STT_BENCHMARK.md` 7. `server/03_TTS_BENCHMARK.md` 8.
`server/04_VAD_WAKEWORD.md` 9. `server/05_DEEPSEEK_DIALOG.md` 10.
`server/06_MCP_TOOL_REGISTRY.md` 11. `server/07_N8N_INTEGRATION.md` 12.
`client/03_XIAOZHI_WEBSOCKET.md` 13. `client/04_CLIENT_DEPLOYMENT.md`
14. `server/08_SERVER_DEPLOYMENT.md` 15.
`server/09_MEMORY_AND_PRIVACY.md` 16. `n8n/01_WORKFLOW_CONTRACTS.md` 17.
`tests/ACCEPTANCE.md`

Не переходить к следующему этапу без запроса пользователя. Этапы,
зависящие от общего протокола, не реализовывать до согласования схем из
`protocol/XIAOZHI_COMPATIBILITY.md`.

## Обязательный workflow Claude Code

Перед правками: 1. изучить текущий репозиторий, README, зависимости и
окружение; 2. сообщить обнаруженную структуру и точки интеграции; 3.
составить план минимальных изменений; 4. обозначить неподтверждённые
предположения.

После правок: 1. запустить unit/integration tests; 2. выполнить
type/lint checks, если они уже настроены; 3. перечислить изменённые
файлы; 4. показать команды проверки; 5. отделить автоматические проверки
от проверок на реальном S905/server; 6. не заявлять об аппаратной
работоспособности без фактического теста.

## Общие требования к реализации

-   Python 3, type hints для публичных интерфейсов.
-   FastAPI + asyncio, Pydantic schemas, httpx.
-   Стандартный logging.
-   Таймауты на все внешние вызовы.
-   Ограниченные очереди и размеры кадров/сообщений.
-   Корректная отмена задач и обработка SIGINT/SIGTERM.
-   Не блокировать UI event loop.
-   Все внешние зависимости скрывать за provider adapters.
-   Секреты только через environment/secrets.
-   `.env`, аудио, модели, логи, БД и временные файлы в `.gitignore`.
-   API key DeepSeek никогда не передавать клиенту.

## Неизвестное оборудование

До GPU-настройки получить точные CPU/GPU/драйверы. Не выбирать ROCm
image, gfx target или GPU execution provider наугад. Vulkan проверить
отдельно. CPU --- обязательный baseline.

## Источники протокола

Использовать upstream документацию XiaoZhi: -
https://github.com/78/xiaozhi-esp32/blob/main/docs/websocket.md -
https://github.com/78/xiaozhi-esp32/blob/main/docs/mcp-protocol.md

Документация предупреждает, что при реализации backend нужно сверять
описание с фактическим кодом. Claude Code обязан проверять конкретные
message fields по исходникам/версии, а не считать этот документ
абсолютной спецификацией.
