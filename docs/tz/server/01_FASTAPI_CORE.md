# Server, этап 1. FastAPI core и сессии

## Цель

Создать центральный FastAPI backend. Он принимает XiaoZhi-compatible
WebSocket соединения, управляет сессиями и координирует аудио, STT, LLM,
tools, TTS и события клиенту.

## Технологии

-   Python 3;
-   FastAPI + Uvicorn;
-   asyncio;
-   Pydantic;
-   httpx;
-   PostgreSQL через async driver/ORM, выбранный после анализа
    зависимостей;
-   Docker Compose на сервере.

Не добавлять Redis в MVP.

## Структура

``` text
server/
├── api/
│   ├── main.py
│   ├── websocket.py
│   └── routes/
├── core/
│   ├── session_manager.py
│   ├── dialog_controller.py
│   ├── state_machine.py
│   └── event_bus.py
├── protocol/
│   ├── xiaozhi_v1.py
│   ├── schemas.py
│   └── opus.py
├── services/
│   ├── vad.py
│   ├── asr.py
│   ├── tts.py
│   └── llm.py
├── providers/
│   ├── asr/
│   └── tts/
├── integrations/
│   ├── n8n.py
│   └── mcp/
├── storage/
└── tests/
```

## Endpoints

-   `GET /health/live`;
-   `GET /health/ready`;
-   `GET /api/v1/status`;
-   `WS /xiaozhi/v1/`.

WebSocket route может быть `/xiaozhi/v1/` для явного protocol version.
Если использовать `/ws/device/{device_id}`, документировать это как
собственное расширение.

## Handshake

-   проверить Authorization bearer token до начала обработки аудио;
-   проверить Protocol-Version=1;
-   проверить Device-Id/Client-Id;
-   получить client hello;
-   проверить `transport=websocket`, `format=opus`, sample
    rate/channels/frame duration;
-   вернуть server hello с session_id и downlink audio params;
-   handshake timeout 10 секунд.

Не принимать binary frames до завершения handshake.

## Session Manager

Одна активная voice session на device_id в MVP. Несколько устройств
должны иметь изолированные sessions.

Хранить: - device_id; - client_id; - session_id; - state; - negotiated
audio params; - current request id; - bounded audio queues; -
cancellation tokens; - timestamps.

При disconnect: - отменить текущие STT/LLM/TTS tasks; - закрыть Opus
state; - очистить очереди; - не выполнять повторно старые tool calls.

## State Machine

Внутренние состояния: `IDLE`, `LISTENING`, `TRANSCRIBING`, `THINKING`,
`EXECUTING_TOOL`, `SYNTHESIZING`, `SPEAKING`, `ERROR`, `DISCONNECTED`.

Клиентские состояния отображаются через XiaoZhi events: - LISTENING -\>
`listen`; - TRANSCRIBING/THINKING/EXECUTING_TOOL/SYNTHESIZING -\>
THINKING/custom; - SPEAKING -\> `tts start/stop`; - эмоция -\> `llm`; -
ошибка -\> `alert`.

Только DialogController меняет состояние. Provider adapters возвращают
результаты и не меняют state самостоятельно.

## Audio pipeline

-   WebSocket binary frame v1 = один Opus packet.
-   Uplink decoder работает с negotiated 16 kHz mono.
-   Decode PCM frames в bounded queue.
-   VAD определяет границы фразы.
-   ASR вызывается после endpoint в MVP.
-   TTS PCM ресемплируется в negotiated downlink rate 24 kHz.
-   Opus encoder отправляет binary frames в WebSocket.
-   Не хранить raw audio постоянно.

## Backpressure

-   Ограничить размер каждого frame и частоту.
-   Ограничить суммарную длительность audio queue.
-   При перегрузке закрыть сессию с понятным кодом или сбросить только
    устаревшие partial frames; не терять финальный ответ молча.
-   Не держать неограниченные asyncio tasks.

## Health checks

`/health/ready` проверяет доступность критических providers. Не
раскрывать секреты/пути моделей.

## Тесты

-   handshake;
-   invalid token/version/audio params;
-   disconnect cleanup;
-   session isolation;
-   state transitions;
-   malformed JSON;
-   invalid Opus frame;
-   bounded queues;
-   cancellation;
-   mock STT/LLM/TTS.

## Критерии приёмки

-   FastAPI принимает только аутентифицированные сессии.
-   Protocol v1 работает с test client.
-   State machine управляет всем циклом.
-   Disconnect освобождает ресурсы.
-   API остаётся доступен при отказе отдельного provider.
