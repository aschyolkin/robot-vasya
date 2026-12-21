# n8n. Workflow contracts

## Роль n8n

n8n выполняет только автоматизации и внешние интеграции. Он не получает
микрофонный аудиопоток, не запускает ASR/TTS, не управляет WebSocket
session и не вызывает DeepSeek напрямую.

FastAPI является единственной точкой оркестрации.

## Общий request contract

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
    "code": "invalid_arguments",
    "message": "Параметры действия некорректны"
  }
}
```

## Общие правила

Каждый webhook workflow: 1. требует authentication; 2. валидирует JSON;
3. проверяет tool name и arguments; 4. выполняет только заранее заданную
операцию; 5. возвращает единый JSON contract; 6. устанавливает
корректный HTTP status; 7. не возвращает credentials/stack traces; 8.
логирует request_id без приватных данных; 9. учитывает idempotency для
повторных запросов; 10. побочные действия выполняет только после
confirmation, проверенного FastAPI.

Для коротких операций использовать Webhook + Respond to Webhook. Для
долгих --- асинхронный workflow с callback/status.

## Первые workflow

### `get_time`

Read-only. Возвращает время и явно настроенный timezone. Не угадывать
timezone пользователя.

### `get_server_status`

Read-only. Только разрешённые метрики. Не принимать shell command из
arguments. Предпочтительно обращаться к фиксированному monitoring
endpoint или заранее подготовленному безопасному handler.

### `get_assistant_status`

Read-only. Получает FastAPI health/status.

### `home_assistant_get_state`

Read-only. Проверять entity id по allowlist/namespace.

### `send_notification`

Побочное действие. Требует confirmation. Получатель/канал только из
allowlist.

### `home_assistant_control`

Не включать в первый релиз. Добавлять отдельно с confirmation и
allowlist entities/services.

## Безопасность

-   n8n UI только LAN/VPN.
-   Webhooks доступны только FastAPI через internal Docker network, если
    возможно.
-   Bearer token/HMAC authentication.
-   Не использовать Execute Command с shell string от LLM.
-   LLM не может передать произвольный URL.
-   Credentials не включать в exported workflow JSON.
-   Разделять read-only и write workflows.
-   Ограничить доступ к n8n credentials.

## Экспорт и сопровождение

-   хранить workflow JSON в `n8n/exports/`;
-   не включать credentials;
-   документировать required env vars;
-   после импорта проверять auth, webhook path и response mode;
-   тестировать на тестовом окружении.

## Критерии приёмки

-   каждый workflow имеет контракт;
-   FastAPI вызывает только registry tools;
-   ответы нормализованы;
-   секреты не попадают в exports;
-   побочные действия защищены подтверждением.
