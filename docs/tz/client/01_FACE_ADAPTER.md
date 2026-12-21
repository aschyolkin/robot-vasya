# Client, этап 1. Интеграция готового лица

## Цель

Подключить существующее лицо к XiaoZhi-compatible событиям, не меняя
визуальный дизайн и не переписывая рендерер.

## Аудит до правок

-   Изучить исходники лица и способ запуска.
-   Найти методы изменения эмоций, состояния, рта, субтитров и очистки.
-   Определить UI framework и thread requirements.
-   Проверить фактическое разрешение/ориентацию 13-дюймового монитора.
-   Не менять графику и композицию.

## FaceAdapter

Создать тонкий адаптер между protocol event dispatcher и существующим
face engine.

Минимальные операции: - `set_state(state)`; - `set_emotion(emotion)`; -
`set_caption(text | None)`; - `set_mouth_level(level: float)`
0.0--1.0; - `clear_caption()`; - `close()`.

Состояния: `IDLE`, `CONNECTING`, `LISTENING`, `THINKING`, `SPEAKING`,
`ERROR`, `OFFLINE`.

Эмоции: `neutral`, `happy`, `sad`, `angry`, `curious`, `confused`,
`surprised`, `thinking`.

Неизвестные значения переводить в neutral/IDLE.

## Сопоставление XiaoZhi events

-   `listen state=start` -\> LISTENING.
-   `stt` -\> показать распознанный текст, если лицо поддерживает
    субтитры.
-   `llm emotion` -\> set_emotion.
-   `tts state=start` -\> SPEAKING.
-   `tts sentence_start` -\> показать текст предложения.
-   `tts state=stop` -\> закрыть рот и очистить caption/вернуться в
    IDLE.
-   WebSocket disconnect -\> OFFLINE.
-   `alert` -\> ERROR или соответствующая эмоция и сообщение.

## Потоки

Все вызовы графического API выполнять в UI thread. WebSocket callbacks
публикуют события в bounded queue. Не блокировать event loop графики.

Состояния и эмоции можно coalesce; caption и audio events должны
сохранять порядок.

## Тестирование

Сделать mock event player, который воспроизводит JSON fixtures протокола
и переключает лицо через все состояния.

Проверить частые события, неизвестные значения, disconnect/reconnect,
отсутствие зависания UI, FPS и RSS на S905.

## Критерии приёмки

-   Дизайн лица не изменён.
-   Все события приходят через FaceAdapter.
-   UI не зависит от сетевого клиента.
-   Ошибка соединения видна пользователю.
-   Есть тестовый режим и README.
