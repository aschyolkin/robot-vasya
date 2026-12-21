# XiaoZhi-compatible WebSocket Protocol --- JARVIS subset

## 1. Цель и границы

Реализовать собственный протокол FastAPI \<-\> Linux S905 client,
используя совместимый поднабор XiaoZhi WebSocket Protocol.

Основные upstream references: -
https://github.com/78/xiaozhi-esp32/blob/main/docs/websocket.md -
https://github.com/78/xiaozhi-esp32/blob/main/docs/mcp-protocol.md

Документация upstream отмечает, что детали необходимо сверять с исходным
кодом. При изменении upstream протокола фиксировать commit/tag, на
который ориентируется реализация.

Не заявлять полную совместимость со всеми ESP32 firmware. Наша цель ---
совместимый поднабор для собственного Linux клиента и возможность
последующей адаптации к XiaoZhi.

## 2. Transport

-   WebSocket.
-   JSON messages отправляются как WebSocket text frames.
-   Audio передаётся как WebSocket binary frames.
-   Protocol version 1.
-   В v1 каждый binary frame содержит ровно один raw Opus packet без
    дополнительного заголовка.
-   Не добавлять WAV header, JSON wrapper или собственную metadata
    структуру к v1 binary packets.

## 3. Handshake headers

Client открывает WebSocket с headers: -
`Authorization: Bearer <device_token>`; - `Protocol-Version: 1`; -
`Device-Id: <stable_device_id>`; - `Client-Id: <persistent_uuid>`.

Не передавать секреты в query string. Device-Id может быть MAC в
upstream устройствах; для нашего клиента использовать стабильный opaque
ID, если сервер не требует MAC. Не публиковать физический MAC в логах.

## 4. Client hello

Пример:

``` json
{
  "type": "hello",
  "version": 1,
  "features": {
    "mcp": true,
    "aec": false
  },
  "transport": "websocket",
  "audio_params": {
    "format": "opus",
    "sample_rate": 16000,
    "channels": 1,
    "frame_duration": 60
  }
}
```

## 5. Server hello

Пример:

``` json
{
  "type": "hello",
  "transport": "websocket",
  "session_id": "server-generated-id",
  "audio_params": {
    "format": "opus",
    "sample_rate": 24000,
    "channels": 1,
    "frame_duration": 60
  }
}
```

Client ждёт корректный hello с timeout (например, 10 секунд). После
timeout соединение закрывается и выполняется reconnect с backoff.

## 6. Audio format

Uplink: - Opus; - mono; - 16 kHz; - 60 ms frame duration initially; -
raw Opus packet in each binary WS frame.

Downlink: - Opus; - mono; - 24 kHz; - same negotiated frame duration; -
raw Opus packet in each binary WS frame.

Сделать frame duration configurable, но default 60 ms для соответствия
типичной XiaoZhi конфигурации. После работоспособного MVP измерить
latency при 20/40 ms. Client использует libopus или совместимую native
библиотеку; не использовать ffmpeg как обязательную зависимость.

PCM input to encoder: signed 16-bit little-endian. Server decodes Opus
to PCM for ASR/VAD. TTS PCM resample to negotiated downlink rate before
Opus encoding.

## 7. Client -\> Server JSON messages

### Start listening

``` json
{
  "session_id": "session-id",
  "type": "listen",
  "state": "start",
  "mode": "manual"
}
```

Supported modes for MVP: - `manual`: start/stop command from UI/key. -
`auto`: server/client continue listening after TTS, only after tested. -
`realtime`: not required in MVP.

### Stop listening

``` json
{
  "session_id": "session-id",
  "type": "listen",
  "state": "stop"
}
```

### Wake word detected

``` json
{
  "session_id": "session-id",
  "type": "listen",
  "state": "detect",
  "text": "Джарвис"
}
```

Not required until wake-word phase.

### Abort

``` json
{
  "session_id": "session-id",
  "type": "abort",
  "reason": "user_cancel"
}
```

### MCP

``` json
{
  "session_id": "session-id",
  "type": "mcp",
  "payload": {
    "jsonrpc": "2.0",
    "method": "notifications/state_changed",
    "params": {"newState": "idle"}
  }
}
```

## 8. Server -\> Client JSON messages

### STT final

``` json
{
  "session_id": "session-id",
  "type": "stt",
  "text": "Какая сегодня погода?"
}
```

Partial STT may be added later. It must not be faked by repeatedly
emitting the same final text.

### LLM emotion

``` json
{
  "session_id": "session-id",
  "type": "llm",
  "emotion": "curious"
}
```

Allowed local emotion enum: `neutral`, `happy`, `sad`, `angry`,
`curious`, `confused`, `surprised`, `thinking`.

Unknown values map to `neutral`. Do not place the full assistant answer
into the `llm.text` field if the upstream client expects that field for
an emoji/glyph. Use `tts.sentence_start` for spoken text/subtitles.

### TTS start / sentence / stop

``` json
{"session_id":"session-id","type":"tts","state":"start"}
{"session_id":"session-id","type":"tts","state":"sentence_start","text":"Сейчас проверю."}
{"session_id":"session-id","type":"tts","state":"stop"}
```

Server sends Opus binary frames after TTS start and before TTS stop.

### Alert

``` json
{
  "session_id": "session-id",
  "type": "alert",
  "status": "Ошибка",
  "message": "Сервер временно недоступен",
  "emotion": "confused"
}
```

### MCP

Use JSON-RPC 2.0 payload inside `type=mcp`.

### Custom extension

Use `type=custom` only for Jarvis-specific events not represented by the
upstream subset. Namespace payload fields,
e.g. `{"namespace":"jarvis","event":"caption_clear"}`.

## 9. State transitions

-   IDLE -\> CONNECTING -\> IDLE/READY.
-   READY -\> LISTENING on listen start.
-   LISTENING -\> THINKING after listen stop and accepted audio.
-   THINKING -\> SPEAKING on tts start.
-   SPEAKING -\> IDLE/READY on tts stop.
-   Any active state -\> IDLE on abort.
-   Connection loss -\> OFFLINE, clear session audio queues, release
    codec state.
-   In manual mode do not auto-resume microphone after TTS.
-   During SPEAKING, client stops sending mic audio (half-duplex MVP).

## 10. MCP JSON-RPC

Wrap JSON-RPC 2.0 in XiaoZhi `type=mcp`: - `initialize`; -
`tools/list`; - `tools/call`; - response with same `id`; - errors using
JSON-RPC error object.

Client may expose only safe device tools: - `self.device.get_status`; -
`self.audio.set_volume`; - `self.display.set_brightness` (only if
implemented).

Server must validate all tool names and arguments. Do not expose reboot,
shell, filesystem, SSH, screenshot or arbitrary command tools.

## 11. Protocol v2/v3

Not in MVP. Do not implement `BinaryProtocol2` or `BinaryProtocol3`
until there is a concrete need for timestamps/AEC or compatibility with
a target firmware.

## 12. Security

-   Validate token before accepting audio.
-   Validate `Device-Id` and `Client-Id`.
-   Set max WS frame size.
-   Limit audio frame rate and session duration.
-   Reject malformed JSON and unexpected binary frames outside
    listening/speaking.
-   No raw audio logs.
-   WSS recommended for untrusted networks; LAN-only deployment may use
    a private network plus firewall, but authentication remains
    mandatory.
-   Never allow `system` reboot command from LLM in MVP.

## 13. Golden tests

Create fixtures for hello, listen start/stop, stt, llm emotion, tts
start/sentence/stop, abort and MCP request/response. Validate
serialization and state transitions. Add a local protocol simulator for
S905 client tests.
