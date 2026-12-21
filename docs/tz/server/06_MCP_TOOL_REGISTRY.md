# Server, этап 6. MCP и Tool Registry

## Цель

Использовать MCP/JSON-RPC идеи XiaoZhi для device tools и единый реестр
инструментов для LLM. Server-side integrations и n8n вызываются только
через allowlist.

## Разделение

1.  Device MCP: FastAPI --- MCP client, S905 --- MCP server для
    локальных функций.
2.  Server Tool Registry: инструменты сервера, включая n8n adapters,
    доступны LLM через function calling.
3.  Не смешивать device MCP transport с server-side n8n webhook
    execution.

## Device MCP

Если client рекламирует `features.mcp=true`, выполнить: -
`initialize`; - `tools/list`; - `tools/call`.

MCP JSON-RPC 2.0 payload передаётся в XiaoZhi wrapper:

``` json
{
  "session_id": "session-id",
  "type": "mcp",
  "payload": {
    "jsonrpc": "2.0",
    "method": "tools/list",
    "params": {"cursor": "", "withUserTools": false},
    "id": 1
  }
}
```

Ожидаемые device tools (только если реализованы): -
`self.device.get_status`; - `self.audio.set_volume`; -
`self.display.set_brightness`.

Не рекламировать инструменты, которых нет. Не предоставлять reboot,
shell, filesystem, SSH, arbitrary command.

## Server Tool Registry

Описание каждого инструмента: - name; - description; - JSON Schema
arguments; - handler; - read_only; - requires_confirmation; -
idempotent; - timeout; - audit category.

LLM получает только схемы разрешённых инструментов. Handler --- заранее
написанный Python код. Никаких dynamic imports/eval/exec/shell.

## Примеры серверных tools

-   `get_time`;
-   `get_server_status`;
-   `get_assistant_status`;
-   `home_assistant_get_state`;
-   `send_notification` (confirmation required).

## MCP response validation

-   JSON-RPC id должен совпадать;
-   проверять result/error;
-   timeout для каждого call;
-   tool output ограничивать по длине;
-   не включать credentials в result;
-   ошибки нормализовать.

## Confirmation policy

Любые действия с побочными эффектами требуют подтверждения пользователя
до вызова handler. Подтверждение привязать к конкретному action
hash/request id и ограничить временем. Ответ LLM не является
подтверждением.

## Тесты

-   initialize/list/call;
-   unknown tool;
-   invalid arguments;
-   mismatched id;
-   timeout;
-   MCP error;
-   confirmation;
-   hidden/user-only tools не видны LLM.

## Критерии приёмки

-   Device tools discovery/call работает через JSON-RPC wrapper.
-   Server tools доступны через registry.
-   Нельзя вызвать произвольную функцию/URL.
-   Все вызовы имеют request_id и audit metadata.
