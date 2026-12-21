# Сверка с upstream XiaoZhi

Основа: `https://github.com/78/xiaozhi-esp32`, ветка `main`,
commit **`a73e9a7e266e3196d1368ba46c30bee0d81f0a64`** (2026-11-04, merge PR #2387). Тегов в истории нет.

Источники (сверено 2026-11-09): `docs/websocket.md`, `docs/mcp-protocol.md`,
`main/protocols/protocol.{h,cc}`, `main/protocols/websocket_protocol.cc`,
`main/application.cc` (`OnIncomingJson`, ~стр. 604–740), `main/mcp_server.cc`, `main/device_state.h`.
Где документация и код расходятся — верим коду (upstream сам об этом предупреждает).

Используем **только протокол v1** (raw Opus в binary frame). v2/v3 (`BinaryProtocol2/3`) не делаем.

## Что совпадает с нашим ТЗ (`docs/tz/protocol/XIAOZHI_COMPATIBILITY.md`)

- Заголовки handshake: `Authorization`, `Protocol-Version`, `Device-Id`, `Client-Id`.
- Client hello: `type, version, features{mcp,aec}, transport="websocket", audio_params{format, sample_rate=16000, channels=1, frame_duration}`.
- Server hello: `type, transport, session_id, audio_params`.
- `listen` start/stop/detect, `abort`, `stt`, `llm`, `tts` start/sentence_start/stop, `alert`, `mcp`, `custom`.
- MCP: JSON-RPC 2.0 в `{"type":"mcp","payload":{…}}`; сервер — MCP-клиент, устройство — MCP-сервер;
  `initialize` → `protocolVersion "2024-11-05"`, `tools/list`, `tools/call`, уведомления без `id`.

## Уточнения из исходников (что важно для реализации)

| # | Тема | Поведение upstream (код) | Решение для «Васи» |
|---|---|---|---|
| 1 | Server hello | Принимается только при `transport == "websocket"`. `session_id`, `audio_params.sample_rate`, `audio_params.frame_duration` необязательны (по умолчанию 24000 / 60). Таймаут ожидания — 10 с | Сервер **всегда** шлёт `session_id` и полный `audio_params`. Клиент: таймаут 10 с, затем reconnect с backoff |
| 2 | `Protocol-Version` | Совпадает с `version` в hello | Обе стороны проверяют `1`, иначе закрыть соединение |
| 3 | `Authorization` | Если в токене нет пробела — дописывается `Bearer ` | Всегда `Bearer <token>`; сервер проверяет до приёма аудио |
| 4 | `Device-Id` | MAC устройства | Стабильный непрозрачный ID (ТЗ п.3). MAC не логировать |
| 5 | Client hello `features` | `mcp: true` всегда; `aec` только если включён; плюс `glyph_push` и `text_font` | К `{"mcp": true, "aec": false}` клиент может добавить `"animation": true` или только `"interruption": true`. Серверу не нужны `glyph_push` и `text_font`. |
| 6 | `listen start` | `mode` всегда присутствует: `auto`/`manual`/`realtime` | Для MVP только `manual` |
| 7 | `listen stop` | Без `mode` | Так же |
| 8 | `listen detect` | `text` — слово активации | `"text": "Вася"` (в ТЗ пример с «Джарвис» — устарел). Только после этапа wake word |
| 9 | `abort.reason` | Либо отсутствует, либо `"wake_word_detected"` | Наш `"user_cancel"` — расширение. Сервер принимает любую строку и отсутствие поля |
| 10 | Состояние THINKING | В upstream **нет**: устройство остаётся в listening до `tts start` | THINKING — локальное состояние клиента после `listen stop`, по сети не передаётся |
| 11 | `tts stop` | В `manual` → idle, иначе → снова listening. Обрабатывается только если устройство в speaking | В `manual` микрофон сам не включаем (ТЗ п.9). Для клиента с animation или interruption сервер при отмене добавляет `"interrupted": true`. |
| 12 | `tts sentence_start` | Субтитр ассистента; без `text` игнорируется | Субтитр на лице. При `features.animation` допустимо [расширение direction](README.md#анимация-на-границе-предложений). |
| 13 | `stt` | Субтитр пользователя; без `text` игнорируется | Субтитр на лице. Только финальный текст |
| 14 | `llm` | Только `emotion` (строка) влияет на экран; `text` — эмодзи | Эмоция из нашего списка, неизвестная → `neutral`. Полный ответ в `llm.text` не класть |
| 15 | `alert` | Если нет **хотя бы одного** из `status`, `message`, `emotion` — сообщение игнорируется | Сервер всегда шлёт все три поля |
| 16 | `custom` | Данные — в объекте `payload`; без `payload` игнорируется | Формат: `{"type":"custom","payload":{"namespace":"jarvis","event":"caption_clear"}}`. В ТЗ пример без обёртки — неточность |
| 17 | `system` (`command: "reboot"`) | Перезагружает устройство | **Не поддерживаем**: клиент отбрасывает с warning (ТЗ п.12, правило 4) |
| 18 | `notify` (`audio_url` + `subtitles`) | Новый тип: устройство само скачивает аудио по URL | **Не поддерживаем**: устройство не ходит по URL от сервера/LLM. Отбрасываем как неизвестный тип |
| 19 | Нет поля `type` / неизвестный `type` | Лог и игнор, соединение не рвётся | Так же; плюс лимит размера сообщения |
| 20 | Binary frames | Downlink в состоянии listening отбрасывается | Клиент проигрывает downlink только в SPEAKING; сервер отбрасывает uplink вне LISTENING |
| 21 | Тишина в канале | Канал считается мёртвым через **120 с** без входящих данных | Сервер шлёт WebSocket ping (например, раз в 30 с); клиент — тот же таймаут 120 с → OFFLINE |
| 22 | Ping/Pong | Устройство отвечает на WebSocket ping | Стандартный ping/pong библиотеки `websockets` |
| 23 | MCP `id` | Запрос с нечисловым `id` отбрасывается без ответа | Сервер использует только целые `id` |
| 24 | MCP `params` | Не объект → запрос отбрасывается | Так же |
| 25 | MCP `notifications/*` | Ответ не отправляется | Так же |
| 26 | MCP ошибки | Неизвестный метод → `-32601`; **неизвестный инструмент → `-32602`** (в документации ошибочно `-32601`); прочее → `-32603` | Как в коде |
| 27 | MCP `initialize.params.capabilities.vision.url` | Устройство запоминает URL для загрузки фото | Игнорируем URL от сервера. Камера использует отдельный [WSS зрения](../server/README.md#зрение-на-truenas) |
| 28 | MCP `tools/list` | Пагинация `cursor`/`nextCursor`; `withUserTools` показывает привилегированные инструменты (reboot, upgrade, snapshot) | Инструментов мало — одна страница, `nextCursor: ""`. Привилегированных инструментов нет вовсе, `withUserTools` игнорируем |

## Имена MCP-инструментов устройства

В ТЗ — свои имена, в upstream — другие. Для совместимости берём **upstream**:

| ТЗ | upstream (берём) | Аргументы |
|---|---|---|
| `self.device.get_status` | `self.get_device_status` | нет |
| `self.audio.set_volume` | `self.audio_speaker.set_volume` | `volume`: integer 0–100 |
| `self.display.set_brightness` | `self.screen.set_brightness` | `brightness`: integer 0–100 (реализовано программным затемнением лица) |

Для function calling LLM сервер переименовывает их (точки недопустимы): `device_get_device_status`,
`device_audio_speaker_set_volume`, `device_screen_set_brightness` (`server/tools/builtin.py`). По проводу MCP
ходят upstream-имена.

## Не берём из upstream

v2/v3, MQTT+UDP, `notify`, `system`, `glyph_push`/`text_font`, `realtime`-режим, привилегированные
MCP-инструменты, загрузку фото по `vision.url`. Состояния устройства `Starting`, `WifiConfiguring`, `Activating`,
`Upgrading`, `AudioTesting` не нужны.
