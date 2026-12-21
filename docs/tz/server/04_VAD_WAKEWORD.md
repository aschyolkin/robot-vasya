# Server, этап 4. VAD и wake word «Джарвис»

## Цель

Реализовать определение конца фразы и затем локальное обнаружение wake
word на сервере. Wake word выключен по умолчанию и добавляется только
после ручного voice cycle.

## VAD

Выбрать один backend: - Silero VAD; - VAD из Sherpa-ONNX; - VAD из
Whisper.cpp.

Не подключать сразу несколько VAD. Проверить качество на реальном
микрофоне и шуме.

VAD должен: - принимать PCM 16 kHz mono после Opus decoder; -
поддерживать pre-roll; - определять начало/конец речи; - использовать
configurable silence timeout; - ограничивать максимальную длительность
utterance; - не накапливать неограниченный PCM buffer.

Ручной listen_stop всегда завершает фразу, даже если VAD не обнаружил
тишину.

## Wake word

Первый кандидат --- Vosk small Russian на сервере: - модель загружается
один раз; - поток PCM приходит с S905 в режиме IDLE_WAKE; - Vosk
проверяет ключевую фразу «Джарвис»; - использовать grammar, если
выбранная модель поддерживает её и тесты показывают улучшение; -
normalise punctuation/case; - cooldown; - debounce; - защита от
повторных срабатываний.

Не использовать Whisper как постоянный wake-word detector.

Если Vosk на сервере даёт много ложных срабатываний, рассмотреть Sherpa
keyword spotting только после проверки наличия подходящей русской
модели.

## Режимы

-   `manual`: клиент запускает listen start/stop.
-   `auto`: после TTS система может вернуться к listening.
-   `wake`: клиент передаёт аудио в режиме ожидания, сервер слушает wake
    word.

В MVP включён только manual. Wake mode включать отдельной настройкой
после приёмки.

## Приватность

-   В wake mode микрофон непрерывно передаёт аудио на домашний сервер.
-   Raw audio не сохраняется.
-   Пользователь должен видеть, что микрофон активен.
-   Нужен физический или программный mute.
-   Не передавать аудио в DeepSeek/n8n.

## Конфигурация

``` yaml
vad:
  provider: silero
  sample_rate: 16000
  silence_timeout_ms: 900
  pre_roll_ms: 400
  max_utterance_seconds: 25

wake_word:
  enabled: false
  provider: vosk
  phrase: "джарвис"
  cooldown_seconds: 2
  command_timeout_seconds: 12
```

## Тестирование

-   короткая/длинная фраза;
-   паузы внутри предложения;
-   фоновый телевизор/шум;
-   30--50 произнесений wake word;
-   30 минут обычной речи без wake word;
-   false positive/false negative;
-   mute;
-   disconnect;
-   resource usage.

## Критерии приёмки

-   VAD отделяет utterances.
-   Ручной режим устойчив.
-   Wake word локально обнаруживается на сервере.
-   Wake mode можно отключить.
-   Нет raw audio persistence.
