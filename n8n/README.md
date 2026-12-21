# Флоу n8n для Васи (ТЗ server/07, n8n/01)

n8n — каталожное приложение TrueNAS (2.47.2, UI `http://10.110.111.2:30109`, контейнер `ix-n8n-n8n-1`).
Флоу Васи **отдельные** от остальных: имя «Vasya — …», id `vasya*`, webhook-пути `vasya-*`. Остальные флоу и
credentials n8n скрипты не читают и не меняют.

| Флоу | Путь | Что делает |
|---|---|---|
| `Vasya — ping (проверка контракта)` | `vasya-ping` | `{"tool":"ping"}` → `{"pong": true, "time"}`; проверка цепочки, LLM не виден |
| `Vasya — погода` | `vasya-weather` | MET Norway (`api.met.no`, без ключа): сейчас / сегодня / завтра / неделя, сутки по `timezone` |

open-meteo.com из этой сети недоступен (таймаут и с ПК, и с NAS), поэтому погода — MET Norway.

## Контракт

Запрос `POST /webhook/<путь>`, заголовок `Authorization: Bearer <VASYA_N8N_TOKEN>` (Header Auth credential
«Vasya — webhook token», id `VasyaWebhookAuth`):

```json
{"request_id": "uuid", "tool": "get_weather", "arguments": {"day": "today", "latitude": 55.75, "longitude": 37.62, "place": "Дом", "timezone": "Europe/Moscow"}}
```

Ответ — всегда `{"request_id", "ok", "data", "error": {"code", "message"} | null}`: 200 — успех, 400 — неверный
запрос (`invalid_request`, `invalid_tool`, `invalid_arguments`), 502 — внешний сервис недоступен
(`service_unavailable`); без токена — 403 от n8n. Каждый флоу проверяет JSON, имя инструмента и аргументы в
Code-узле (лишние ключи — ошибка), адрес внешнего API фиксирован, редиректы выключены, Execute Command нет.
Успешные выполнения не сохраняются (`saveDataSuccessExecution: none`), ошибки — сохраняются (с request_id).

Координаты и часовой пояс погоды задаёт **сервер** из своих настроек (`VASYA_WEATHER_LATITUDE/LONGITUDE/PLACE`,
`VASYA_TIMEZONE`); LLM выбирает только `day`. Без координат инструмент `get_weather` не регистрируется.

## Файлы

| | |
|---|---|
| `build_workflows.py` | генератор экспорта (код Code-узлов — здесь) → `exports/*.json` |
| `exports/` | экспорт флоу без credentials (только ссылка на credential по id/имени) |
| `deploy.sh` | импорт в n8n на NAS: credential с токеном (временный файл в контейнере удаляется), флоу, `publish:workflow`, перезапуск n8n |
| `tests/test_workflows.py` | структура экспорта, отсутствие секретов, логика Code-узлов в node.js |

```bash
python3 n8n/build_workflows.py                       # пересобрать экспорт
python3 -m unittest discover -s n8n/tests -t .        # тесты (нужен node для проверки Code-узлов)
NAS_PASSWORD_FILE=~/.config/vasya/nas.pw N8N_TOKEN_FILE=~/.config/vasya/n8n.token n8n/deploy.sh
```

Токен — `~/.config/vasya/n8n.token` (0600) на ПК; на NAS — `VASYA_N8N_TOKEN` в `secrets/vasya.env`
(`server/deploy/deploy.sh --init-secrets` с `N8N_TOKEN_FILE`) и в credential n8n. Сменить токен — оба скрипта заново.

Новый флоу: функция в `build_workflows.py` + строка в `server/tools/n8n_tools.py` (`N8N_TOOLS`: имя, путь,
схема, политика). Побочное действие — `read_only=False`, `requires_confirmation=True`: сервер вызовет n8n только
после «да» пользователя; повторов для неидемпотентных нет.
