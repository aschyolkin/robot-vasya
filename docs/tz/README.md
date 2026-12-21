# JARVIS --- FastAPI + XiaoZhi protocol concepts

Этот комплект ТЗ описывает собственный FastAPI backend и Linux-клиент
S905. Используются идеи и совместимый поднабор протокола XiaoZhi, но не
требуется запускать XiaoZhi Server.

## Основная архитектура

-   S905: готовое лицо, ALSA, Opus, WebSocket client.
-   Server: FastAPI, STT, VAD, TTS, DeepSeek, MCP/tool registry,
    PostgreSQL.
-   n8n: workflow для внешних интеграций.
-   DeepSeek: облачный интеллект.

## Документы

  -------------------------------------------------------------------------
  Файл                                  Назначение
  ------------------------------------- -----------------------------------
  `CLAUDE.md`                           Общие правила

  `architecture/ARCHITECTURE.md`        Системная архитектура

  `protocol/XIAOZHI_COMPATIBILITY.md`   Протокол и совместимый поднабор

  `client/01_FACE_ADAPTER.md`           Интеграция готового лица

  `client/02_AUDIO_OPUS.md`             ALSA и Opus на S905

  `client/03_XIAOZHI_WEBSOCKET.md`      WebSocket-клиент

  `client/04_CLIENT_DEPLOYMENT.md`      systemd и Armbian

  `server/01_FASTAPI_CORE.md`           FastAPI и state machine

  `server/02_STT_BENCHMARK.md`          Сравнение ASR для русского

  `server/03_TTS_BENCHMARK.md`          Сравнение русских голосов

  `server/04_VAD_WAKEWORD.md`           VAD и wake word

  `server/05_DEEPSEEK_DIALOG.md`        LLM и диалог

  `server/06_MCP_TOOL_REGISTRY.md`      MCP и реестр инструментов

  `server/07_N8N_INTEGRATION.md`        Интеграция n8n

  `server/08_SERVER_DEPLOYMENT.md`      Docker Compose, GPU и эксплуатация

  `server/09_MEMORY_AND_PRIVACY.md`     История и память

  `n8n/01_WORKFLOW_CONTRACTS.md`        Контракты workflow

  `tests/ACCEPTANCE.md`                 Сквозные проверки
  -------------------------------------------------------------------------

## Как использовать с Claude Code

1.  Распаковать комплект в корень репозитория.
2.  Открыть Claude Code в этой директории.
3.  Попросить прочитать `CLAUDE.md`, `README.md`,
    `architecture/ARCHITECTURE.md` и
    `protocol/XIAOZHI_COMPATIBILITY.md`.
4.  Сначала выполнить аудит готового лица и оборудования без изменений.
5.  Передавать одно ТЗ за раз.
6.  Проверять критерии приёмки на реальном оборудовании.

Пример первого запроса:

> Прочитай CLAUDE.md, README.md, architecture/ARCHITECTURE.md и
> protocol/XIAOZHI_COMPATIBILITY.md. Изучи текущий репозиторий и готовое
> лицо. Ничего пока не меняй. Опиши, как существующее лицо интегрировать
> через FaceAdapter, какие методы уже есть, какие данные оборудования
> неизвестны и какой минимальный план этапа 1.

## Важные оговорки

-   S905 не запускает ML-модели.
-   WebSocket Protocol v1 использует JSON text frames и raw Opus binary
    frames.
-   Не реализовывать v2/v3 без необходимости.
-   ASR/TTS выбираются по benchmark русской речи, а не по популярности
    проекта.
-   Silero v5_6_ru имеет CC-NC-BY лицензию моделей; проверить
    пригодность для сценария использования.
-   Piper runtime и voice model имеют отдельные условия лицензирования.
-   AMD GPU неизвестна. GPU acceleration не обязательна.
