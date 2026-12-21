# Client, этап 3. XiaoZhi-compatible WebSocket client

## Цель

Реализовать WebSocket-клиент для собственного FastAPI backend по
поднабору XiaoZhi Protocol v1.

Подробный wire contract находится в `protocol/XIAOZHI_COMPATIBILITY.md`.
Не дублировать message definitions в нескольких местах: использовать
общие схемы/fixtures.

## Handshake

Headers: - `Authorization: Bearer <device_token>`; -
`Protocol-Version: 1`; - `Device-Id`; - `Client-Id`.

После соединения отправить `hello` с `version=1`, `transport=websocket`,
`features` и uplink audio_params.

Дождаться server hello с session_id и downlink audio_params. Таймаут
handshake configurable (default 10s).

## Обработка сообщений

Client -\> server: - hello; - listen start/stop; - abort; - mcp JSON-RPC
messages; - binary raw Opus uplink frames.

Server -\> client: - hello; - stt; - llm emotion; - tts
start/sentence_start/stop; - abort/alert; - mcp; - binary raw Opus
downlink frames.

## Dispatcher

Создать единый dispatcher: - валидирует JSON schema; - проверяет
session_id; - маршрутизирует события FaceAdapter, AudioPlayback и MCP
client; - неизвестные типы безопасно игнорирует с ограниченным warning
log; - malformed JSON не завершает процесс.

Binary frames разрешены только в корректных состояниях. Uplink frames
отправлять только после listen start и до listen stop. Downlink
принимать только между TTS start и stop.

## Reconnect

-   exponential backoff + jitter;
-   max backoff 30 sec;
-   при disconnect закрыть текущую сессию, сбросить Opus state, очистить
    audio queues;
-   лицо OFFLINE;
-   после reconnect выполнить новый hello и получить новый session_id;
-   не повторять автоматически старую команду или tool call.

## Protocol v1 scope

Не реализовывать v2/v3, MQTT+UDP, OTA/system reboot, glyph push и
voiceprint recognition.

## MCP client

Если client рекламирует `features.mcp=true`, поддержать
initialize/tools/list/tools/call для локальных device tools. Если MCP
пока не реализован, выставить false, не рекламировать несуществующую
функцию.

## Security

-   token хранить в EnvironmentFile или root-readable secret;
-   не передавать token в query;
-   WSS для недоверенных сетей;
-   ограничить WS max_size;
-   проверять размер Opus packets;
-   не логировать аудио и секреты.

## Тестирование

Mock server: - hello success/failure; - auth rejected; - malformed
JSON; - unexpected binary; - listen cycle; - tts cycle; - abort; -
disconnect during listening/speaking; - reconnect; - session id
mismatch.

## Критерии приёмки

-   Клиент соединяется с FastAPI.
-   Protocol v1 проходит golden tests.
-   Audio frames в правильном порядке.
-   Состояния лица совпадают с событиями.
-   Reconnect не создаёт повторных команд.
