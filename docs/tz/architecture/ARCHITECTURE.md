# Архитектура JARVIS

## 1. Компоненты

### Client: S905 / Armbian / ARM64 / 1 GB RAM

-   готовое полноэкранное лицо;
-   USB microphone capture через ALSA;
-   Opus encode/decode через libopus;
-   WebSocket клиент;
-   воспроизведение аудио;
-   отображение состояний, эмоций и субтитров;
-   локальная кнопка/клавиша mute/activate;
-   никаких STT/TTS/LLM моделей и Docker.

### Server: Linux / 16 GB RAM / AMD GPU

-   FastAPI --- главный orchestrator;
-   WebSocket endpoint с XiaoZhi-compatible subset;
-   Opus decode/encode;
-   VAD;
-   ASR provider adapter (Whisper.cpp / Sherpa-ONNX benchmark);
-   TTS provider adapter (Silero / Piper benchmark);
-   DeepSeek API client;
-   MCP/device tools;
-   server-side tool registry;
-   n8n adapter;
-   PostgreSQL.

## 2. Архитектура потоков

``` mermaid
flowchart TB
  subgraph CLIENT["S905 Client"]
    FACE["Existing Face Engine"]
    ALSA["USB Mic / ALSA"]
    OPUSC["Opus Codec"]
    WS["XiaoZhi WebSocket Client"]
    PLAY["Audio Playback"]
    FACE <--> WS
    ALSA --> OPUSC --> WS
    WS --> OPUSC --> PLAY
  end

  subgraph SERVER["Home Linux Server"]
    API["FastAPI Orchestrator"]
    WSAPI["WebSocket Protocol Adapter"]
    DEC["Opus Decode / Encode"]
    VAD["VAD"]
    ASR["ASR Provider"]
    LLM["DeepSeek API Client"]
    TTS["TTS Provider"]
    MCP["MCP / Tool Registry"]
    N8N["n8n Adapter"]
    DB[("PostgreSQL")]
    API <--> WSAPI
    WSAPI <--> DEC
    DEC --> VAD --> ASR --> API
    API <--> LLM
    API --> TTS --> DEC
    API <--> MCP
    MCP <--> N8N
    API <--> DB
  end

  WS <-->|WebSocket JSON + Opus binary| WSAPI
```

## 3. Поток ручного диалога (MVP)

1.  Client устанавливает WebSocket соединение с сервером.
2.  Проходит XiaoZhi hello handshake.
3.  Пользователь нажимает локальную клавишу/кнопку или запускает
    прослушивание через UI.
4.  Client отправляет `listen state=start mode=manual`.
5.  Client отправляет binary Opus frames (uplink 16 kHz mono).
6.  Server декодирует Opus в PCM и определяет конец фразы через listen
    stop и/или VAD.
7.  ASR provider распознаёт русский текст.
8.  Server отправляет `stt` с финальной транскрипцией.
9.  FastAPI передаёт текст и ограниченную историю в DeepSeek.
10. Если LLM запросила tool, FastAPI валидирует tool registry и
    выполняет действие через MCP/n8n.
11. FastAPI получает финальный текст и emotion.
12. Server отправляет `llm` emotion и `tts state=start`.
13. TTS синтезирует фразу/предложения; server преобразует PCM в Opus
    downlink 24 kHz.
14. Server отправляет `tts sentence_start` и binary Opus frames.
15. Server отправляет `tts state=stop`.
16. Client возвращается в IDLE либо продолжает listening в auto mode.

## 4. Wake word после MVP

-   Client поддерживает WebSocket audio channel в режиме ожидания.
-   Server Vosk обрабатывает uplink Opus после декодирования.
-   При обнаружении «Джарвис» сервер посылает клиенту
    `listen state=detect`/событие активации и переводит сессию в
    LISTENING.
-   VAD отделяет команду, ASR распознаёт её.
-   Raw audio не сохраняется.
-   В режиме ожидания пользователь может отключить микрофон.

Не реализовывать постоянную отправку аудио, пока не готов ручной
сценарий.

## 5. ASR

Сменный интерфейс `ASRProvider`. Кандидаты: - whisper.cpp `small`
quantized как quality baseline; - whisper.cpp `medium` quantized, если
хватает CPU/GPU; - Sherpa-ONNX Russian Zipformer int8; - Sherpa-ONNX
T-one Russian streaming CTC как low-latency эксперимент.

Сравнить точность и latency на реальных фразах. Не загружать несколько
моделей одновременно в production.

## 6. TTS

Сменный интерфейс `TTSProvider`. Кандидаты: - Silero TTS v5_6_ru
(естественность, ударения, омографы, вопросы; license CC-NC-BY); - Piper
ru_RU medium voices (Denis/Dmitri/Irina/Ruslan; проверить MODEL_CARD
каждой модели); - RHVoice как дополнительный лёгкий fallback только при
необходимости.

Начать с benchmark голосов. Не фиксировать голос до прослушивания.

## 7. VAD и wake word

-   VAD: Silero VAD или один из VAD механизмов Sherpa/Whisper. Выбрать
    один.
-   Wake word: Vosk на сервере как первый кандидат, выключен по
    умолчанию.
-   В MVP activation manual.
-   Не использовать Whisper для постоянного wake-word detection.

## 8. Протокол

-   XiaoZhi WebSocket Protocol v1 subset.
-   JSON text messages.
-   Binary WebSocket frame = один raw Opus packet (v1).
-   Uplink: Opus mono 16 kHz.
-   Downlink: Opus mono 24 kHz.
-   Frame duration default 60 ms, configurable.
-   Handshake headers: Authorization, Protocol-Version, Device-Id,
    Client-Id.
-   Message types: hello, listen, stt, llm, tts, abort, mcp, alert,
    custom.
-   Не реализовывать system reboot/update команды.
-   Не реализовывать binary protocol v2/v3 на первом этапе.

Подробности --- `protocol/XIAOZHI_COMPATIBILITY.md`.

## 9. MCP и n8n

-   Client может предоставлять ограниченные device tools через MCP
    (например, `self.audio.set_volume`, `self.display.set_brightness`,
    `self.device.get_status`).
-   FastAPI --- MCP client для device tools.
-   Server-side tools находятся в Tool Registry и могут быть вызваны LLM
    через function calling.
-   n8n actions доступны как server-side tools через фиксированные
    authenticated webhooks.
-   LLM не получает произвольные URLs, shell, SSH или Execute Command.
-   Любые побочные действия требуют confirmation policy.

## 10. Хранилище

PostgreSQL: - sessions; - messages; - memories; - tool_calls (metadata
only); - device_registry.

Separate DB/user для n8n. Не хранить raw audio. Retention транскриптов
настраиваемый. Долговременная память --- только с явным согласием.

## 11. Неизвестные аппаратные параметры

Перед настройкой GPU выполнить:

``` bash
uname -a
uname -m
lscpu
free -h
lspci -nnk | grep -A3 -Ei 'VGA|3D|Display'
vulkaninfo --summary
rocminfo | grep -E 'Name:|gfx' | head -40
```

Не выбирать ROCm image/target до получения результатов. CPU path
обязателен.
