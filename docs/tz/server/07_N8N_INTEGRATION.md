# Server, этап 7. Интеграция n8n

## Цель

Подключить n8n как workflow engine для внешних автоматизаций. n8n не
обрабатывает аудио, не является voice session controller и не доступен
LLM напрямую.

## Архитектура

DeepSeek tool call -\> FastAPI Tool Registry -\> N8NClient -\>
authenticated n8n webhook -\> workflow -\> normalized result -\> FastAPI
-\> LLM/TTS.

FastAPI хранит фиксированную таблицу соответствий tool name -\> webhook
path. Не принимать URL от LLM.

## N8NClient

Метод: `execute(tool_name, arguments, request_id) -> ToolResult`

Требования: - fixed base URL; - fixed path registry; - bearer token или
HMAC; - timeout; - ограниченный retry только для идемпотентных
операций; - idempotency key/request_id; - response schema validation; -
ошибки нормализовать; - не логировать credentials.

## Contract

Request:

``` json
{
  "request_id": "uuid",
  "tool": "get_server_status",
  "arguments": {}
}
```

Success:

``` json
{
  "request_id": "uuid",
  "ok": true,
  "data": {},
  "error": null
}
```

Error:

``` json
{
  "request_id": "uuid",
  "ok": false,
  "data": null,
  "error": {
    "code": "service_unavailable",
    "message": "Сервис временно недоступен"
  }
}
```

## Workflow design

Для коротких действий использовать Webhook + Respond to Webhook. Для
долгих операций --- асинхронный workflow с callback/status; не
удерживать voice session indefinitely.

Каждый workflow: - проверяет auth; - валидирует JSON и tool name; -
проверяет аргументы; - выполняет фиксированную задачу; - возвращает
нормализованный JSON; - не возвращает stack trace/credentials; -
логирует request_id.

## Первые workflows

Read-only: - get_time; - get_server_status; - get_assistant_status; -
home_assistant_get_state.

С побочными эффектами: - send_notification (после подтверждения); -
home_assistant_control (отдельный этап, confirmation required).

Не использовать Execute Command node с shell input от LLM.

## Сеть и security

-   n8n UI только LAN/VPN.
-   n8n webhooks доступны FastAPI во внутренней Docker network.
-   не публиковать webhook без authentication.
-   отдельные credentials и PostgreSQL database/user.
-   секреты в Docker secrets/environment, не в workflow export.
-   запрет arbitrary URL и SSRF через arguments.

## Тестирование и критерии

Проверить auth, invalid tool, invalid args, timeout, retries, duplicate
request_id, workflow failure и confirmation. n8n не может выполнять
действия вне allowlist.
