# Server, этап 5. DeepSeek и диалоговый controller

## Цель

Подключить DeepSeek API и реализовать диалоговый цикл. FastAPI ---
единственный владелец session state и tool execution policy.

## API client

Использовать `httpx` и актуальный OpenAI-compatible Chat Completions
endpoint DeepSeek.

Environment: - `DEEPSEEK_API_KEY`; - `DEEPSEEK_BASE_URL`; -
`DEEPSEEK_MODEL`.

Не хардкодить model name. Сверять параметры API с актуальной официальной
документацией перед реализацией.

## Контракт ответа

Использовать Pydantic schema. Для простого ответа:

``` json
{
  "text": "Добрый вечер. Чем могу помочь?",
  "emotion": "neutral"
}
```

Допустимые эмоции: `neutral`, `happy`, `sad`, `angry`, `curious`,
`confused`, `surprised`, `thinking`.

Для tools использовать function calling/tool_calls, если выбранная
модель поддерживает. Иначе использовать строгий JSON mode с тем же
allowlist contract. Не парсить свободный текст регулярками как команду.

## Диалоговый цикл

1.  Получить финальный текст ASR.
2.  Получить ограниченную историю.
3.  Отправить user message в DeepSeek.
4.  Проверить ответ и emotion.
5.  Если tool call отсутствует --- отправить text/emotion в TTS.
6.  Если tool call есть --- проверить registry, schema, confirmation
    policy.
7.  Выполнить только разрешённый инструмент.
8.  Добавить tool result в контекст.
9.  При необходимости запросить у LLM финальную формулировку.
10. Передать текст в TTS.

LLM не может напрямую передать shell command, URL, SQL или Python code.

## System prompt

Вынести в файл: - русский язык; - лаконичный технологичный помощник; -
спокойный характер; - не утверждать, что действие выполнено до
результата; - эмоции сдержанные; - tools вызываются только через
разрешённые схемы; - не раскрывать chain-of-thought.

## Сеть

-   connect/read/write timeouts;
-   max tokens;
-   одна retry только на временные ошибки/429/5xx;
-   не retry 400/401/403;
-   один active turn per session в MVP;
-   отменять безопасно при disconnect;
-   не логировать ключи и приватный prompt.

## Тесты

-   mock HTTP;
-   success;
-   invalid schema;
-   unknown emotion;
-   invalid tool;
-   timeout;
-   401/429/500;
-   cancellation;
-   history size;
-   no secrets in logs.

## Критерии приёмки

-   Русский текст проходит STT -\> DeepSeek -\> TTS.
-   Эмоция передаётся в `llm` event.
-   Ошибки API не ломают WebSocket.
-   Tool calls не обходят registry.
