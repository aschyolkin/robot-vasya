# protocol/ — общий протокол клиента и сервера

Поднабор XiaoZhi WebSocket **v1**: JSON в text frames, один raw Opus-пакет в каждом binary frame.
ТЗ — `../docs/tz/protocol/XIAOZHI_COMPATIBILITY.md`; сверка с upstream (commit `a73e9a7`) и все
принятые решения — **`UPSTREAM.md`**.

Ядро без внешних зависимостей (стандартная библиотека Python ≥ 3.10) — одинаково работает на S905
и на сервере. Сервер может обернуть модели в pydantic у себя.

| Модуль | Что делает |
|---|---|
| `audio.py` | версия протокола, частоты (16/24 кГц), кадр 60 мс, лимит Opus-пакета |
| `animation.py` | разрешённые эмоции и жесты, проверка подсказки к предложению |
| `messages.py` | dataclass-модели: `ClientHello`, `ServerHello`, `Listen`, `Abort`, `Stt`, `Llm`, `Tts`, `Alert`, `Mcp`, `Custom`, `Unknown` |
| `codec.py` | `decode(raw, direction)` / `encode(msg)`, лимиты (64 КБ кадр, 2000 символов текст), `ProtocolError` |
| `states.py` | `AssistantState` (+ `CONNECTING`, `OFFLINE`), `Event`, `transition()`, `event_for()` |
| `mcp.py` | JSON-RPC 2.0, белый список инструментов приставки, `DeviceMcpServer` |
| `scenario.py` | загрузка сценариев `tests/fixtures/protocol/scenarios/`, `walk()` — прогон через автомат |
| `opus.py` | libopus через ctypes (`OpusDecoder`/`OpusEncoder`) — общий для сервера и клиента; нужен системный libopus0, из `__init__` не импортируется |
| `simulator.py` | сервер/клиент по сценарию поверх `websockets` (только для тестов и отладки) |

```python
from protocol import decode, encode, Direction, ProtocolError, Unknown
msg = decode(text_frame, Direction.SERVER_TO_CLIENT)   # ProtocolError -> warning, кадр отбросить
if isinstance(msg, Unknown): ...                        # system/notify/... -> warning, игнор
```

## Анимация на границе предложений

Клиент может передать `"animation": true` в `hello.features`. Только тогда сервер
добавляет необязательное поле `direction` к `tts.sentence_start` перед звуком
этого предложения. Отдельного сообщения или подтверждения нет. Событие
`llm.emotion` остаётся общей эмоцией ответа. Старые клиенты получают прежний JSON.

```json
{
  "session_id": "sess-0001",
  "type": "tts",
  "state": "sentence_start",
  "text": "Сейчас проверю.",
  "direction": {"id": 1, "emotion": "thinking", "gesture": "chin", "intensity": 0.65}
}
```

| Поле | Правило |
|---|---|
| `id` | Целое число от 1. Сервер увеличивает его для каждого предложения в сессии, в том числе после `abort` и между ответами. |
| `emotion` | Одна из 20 эмоций [EMOTIONS](animation.py). |
| `gesture` | `auto` (по эмоции), `none` (без жеста), `listen`, `chin`, `shrug`, `cross` или `nod`. |
| `intensity` | Число от 0 до 1 включительно. Логические значения недопустимы. |

Все четыре поля обязательны внутри `direction`. Если поле лишнее, отсутствует
или неверно, кодек игнорирует всю подсказку. Речь и субтитры сохраняются.
В `tts.start` и `tts.stop` подсказок нет. Жест выбирается из локального списка
и не вызывает инструменты. Клиент игнорирует повторные и устаревшие номера,
сбрасывает текущую анимацию при отмене и начинает отсчёт заново в новой сессии.
При отмене речи сервер передаёт клиенту с `animation`, `playback` или `interruption` `"interrupted": true`
в `tts.stop`. Клиент сразу очищает звук, субтитры и позу. При обычном завершении
поле отсутствует, клиент доигрывает хвост. Строки и числа в этом поле игнорируются.
Для прерывания без подсказок достаточно `"interruption": true` в `hello.features`.
Для отката достаточно убрать `animation` из `hello.features` и переподключиться.

## Подсказки для строки статуса

В режиме без кнопки сервер отправляет необязательное событие `custom`.

```json
{"type":"custom","session_id":"sess-0001","payload":{"namespace":"jarvis","event":"speech_status","state":"hearing"}}
```

Значения `hearing`, `recognizing` и `checking` обозначают начало речи,
обработку реплики и проверку перебивания. Причины пропуска передаются кодами
`no_wake`, `unclear`, `other_voice` и `asr_error`.
Событие не содержит текста, не требует подтверждения и не меняет состояние
протокола. Неизвестные коды игнорируются. Принятие команды по-прежнему
обозначают `jarvis/attention` со значением `thinking` и сообщение `stt`.
Начало и конец ответа определяются по `tts` и локальному воспроизведению.

## Окно камеры

Клиент с камерой объявляет `features.camera_preview=true` в `hello`.
Голосовая команда управляет только окном в текущей сессии.

```json
{"type":"custom","session_id":"sess-0001","payload":{"namespace":"jarvis","event":"camera_preview","visible":true}}
```

Значение `visible` должно быть логическим. При `false` и при разрыве сессии
клиент закрывает окно. Видео передаётся по отдельному соединению зрения.

## Подтверждение вывода звука

Клиент с динамиком объявляет `"playback": true` в `hello.features`. Тогда сразу
после `tts.start` сервер отправляет `custom` с событием `start`. После последнего
аудиокадра каждой фразы идёт событие `sentence_end`. Формат событий версии 1
показан в порядке отправки. Третья строка идёт от клиента к серверу.

```jsonl
{"type":"custom","session_id":"sess-0001","payload":{"namespace":"playback","version":1,"event":"start","request_id":"4"}}
{"type":"custom","session_id":"sess-0001","payload":{"namespace":"playback","version":1,"event":"sentence_end","request_id":"4","sentence_id":1}}
{"type":"custom","session_id":"sess-0001","payload":{"namespace":"playback","version":1,"event":"played","request_id":"4","sentence_id":1}}
```

`request_id` - строка в пределах сессии. `sentence_id` отсчитывает озвученные
фразы с 1 в каждом ответе независимо от `direction.id`. Клиент оценивает
завершение по графику вывода PCM и буферу. Для последней фразы он также
ждёт успешного выхода плеера после `tts.stop`. При отмене, ошибке или потере
кадров оставшиеся подтверждения не отправляются. Сервер игнорирует дубликаты,
чужие запросы и номера за пределами отправленного ответа.

Подтверждение `played` накопительное. Оно означает программное завершение
вывода по указанную фразу включительно. Физическую слышимость оно не гарантирует.
После `tts.stop` сервер ждёт последнее подтверждение до 10 секунд. При отмене,
замене, отключении или ошибке в контекст попадают только подтверждённые фразы.
Если их нет, сохраняется только запрос с причиной завершения. У старого клиента
после штатного завершения сервер сохраняет отправленный текст с пометкой
`delivery=unknown`. Формат сообщений v1 прежний.

## Проверка

```bash
cd ~/robot
python3 -m unittest discover -s tests            # без websockets 4 теста симулятора пропускаются
.venv/bin/python -m unittest discover -s tests   # с симулятором
.venv/bin/python -m protocol.simulator server tests/fixtures/protocol/scenarios/full_cycle.json
.venv/bin/python -m protocol.simulator client ws://127.0.0.1:8000/xiaozhi/v1/ tests/fixtures/protocol/scenarios/full_cycle.json --token <токен>
```

Клиент-симулятор, как приставка, берёт `session_id` из server hello: `sess-0001` в сценариях — образец, он
подменяется в исходящих сообщениях и при сравнении входящих. Против `server/` (mock-провайдеры) проходит
`full_cycle.json`; остальные сценарии описывают поведение сервера-сценария (обрыв, system/notify) и годятся
только для `simulator server`.

Замер на S905 (2026-11-09): импорт пакета +5,7 МБ RSS, 250 мс; `decode` — 43 мкс на сообщение.
Для сравнения на ПК pydantic 2.10 давал +15 МБ сверх dataclasses и был в 5 раз медленнее — поэтому без него.
