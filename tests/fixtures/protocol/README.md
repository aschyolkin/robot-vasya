# Образцовые сообщения протокола (golden fixtures)

Сверены с upstream XiaoZhi — см. `../../../protocol/UPSTREAM.md`. Проверяются `../../test_protocol.py`.

| Каталог | Что внутри | Ожидание |
|---|---|---|
| `messages/` | корректные сообщения; префикс — направление: `c2s_` клиент → сервер, `s2c_` сервер → клиент | `decode()` → `encode()` даёт тот же JSON |
| `unknown/` | неизвестные/неподдерживаемые типы (`system`, `notify`, `iot`, …) | `decode()` → `Unknown`, получатель пишет warning и игнорирует |
| `invalid/` | `{"direction": "c2s"\|"s2c", "raw": "<text frame>"}` | `decode()` → `ProtocolError` |
| `scenarios/` | сценарии сессий | переходы состояний совпадают с полями `state` |

## Формат сценария

```json
{
  "name": "full_cycle",
  "description": "…",
  "initial_state": "CONNECTING",
  "mode": "manual",
  "steps": [
    {"client": {…}, "state": "CONNECTING"},
    {"delay": 0.2, "server": {…}, "state": "IDLE"},
    {"audio": {"from": "server", "frames": 30}},
    {"raw": "{битый json"},
    {"disconnect": true, "state": "OFFLINE"},
    {"event": "connect", "state": "CONNECTING"},
    {"delay": 3.0, "state": "IDLE"}
  ]
}
```

Шаг — одно действие (или ни одного — тогда это пауза/проверка):

| Ключ | Значение |
|---|---|
| `client` | клиент отправляет это JSON-сообщение (симулятор ждёт его, `--replay` применяет локально) |
| `server` | сервер отправляет это JSON-сообщение |
| `raw` | сервер отправляет text frame как есть (для битого JSON) |
| `audio` | `{"from": "client"\|"server", "frames": N}` — N Opus-кадров по 60 мс |
| `disconnect` | соединение оборвалось |
| `event` | локальное событие клиента: `connect`, `disconnected`, `error`, `recover`, `shutdown` |
| `delay` | пауза перед шагом, с (0–60) |
| `state` | ожидаемое состояние клиента после шага |
| `note` | комментарий |

Fixtures сгенерированы один раз и правятся руками; `session_id` во всех — `sess-0001`.
