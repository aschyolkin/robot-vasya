# Server, этап 3. TTS provider и выбор русского голоса

## Цель

Выбрать естественный русскоязычный голос. Пользователь ставит качество
русского выше привязки к конкретному движку. Создать `TTSProvider`
interface и сравнить Silero и Piper.

## Интерфейс

`synthesize(text, voice, settings) -> AudioChunkStream`

AudioChunk: - PCM int16; - sample_rate; - channels; - sequence/order
metadata; - final flag.

Если provider генерирует полный WAV, адаптер может выдавать ограниченные
chunks после декодирования. Не загружать неограниченные audio buffers в
RAM.

## Кандидат A: Silero v5_6_ru

Upstream: https://github.com/snakers4/silero-models

Проверить model `v5_6_ru`, speakers: - aidar; - baya; - kseniya; -
xenia; - eugene.

Официальная документация указывает поддержку русского языка,
автоматических ударений, омографов, вопросительной интонации,
emphasis/exclamations и sample rates 8/24/48 kHz.

Критически важно: модельные веса Silero v5_6_ru распространяются по
CC-NC-BY (non-commercial). Перед выбором проверить актуальную лицензию.
Если предполагается коммерческое использование или распространение с
ограничениями, не выбирать этот голос без отдельной правовой проверки.

Silero может работать на CPU; GPU acceleration не обязательна. Проверить
потребление RAM и latency на сервере.

## Кандидат B: Piper

Upstream: https://github.com/OHF-Voice/piper1-gpl

Проверить русские ru_RU medium voices: - denis; - dmitri; - irina; -
ruslan.

Piper имеет Python API, HTTP server и chunk synthesis API. Runtime и
voice model лицензируются отдельно. Для каждой модели скачать/прочитать
MODEL_CARD и зафиксировать лицензию.

Piper может быть более лёгким вариантом и хорошим fallback, но решение
принимается после прослушивания.

## Не добавлять в MVP

-   FishSpeech / GPT-SoVITS / XTTS без отдельного обоснования GPU/RAM и
    лицензий.
-   Облачный TTS.
-   Несколько одновременных синтезаторов.

## Русский voice benchmark

Подготовить одинаковые фразы: - приветствие; - вопрос; - сложные
ударения/омографы; - числа/даты; - английские названия; - длинное
предложение; - эмоциональная реплика; - аббревиатуры и технические
термины.

Прослушать через фактический динамик робота. Оценить: -
естественность; - дикцию; - ударения; - интонацию; - тембр; -
скорость; - задержку до первого аудиочанка; - размер модели и RAM.

Выбрать один основной голос. Сохранить тестовые WAV локально, не
коммитить без необходимости.

## Streaming и Opus

-   TTS выдаёт PCM chunks или WAV.
-   Разделять длинные ответы по предложениям, чтобы быстрее начинать
    речь.
-   Ресемплировать PCM в negotiated downlink sample rate (24 kHz mono).
-   Opus encode по frame duration из handshake.
-   Отправлять `tts start`, `tts sentence_start`, Opus binary frames,
    `tts stop`.
-   Синхронизацию рта считать по PCM envelope на клиенте.

В MVP можно синтезировать одно предложение целиком и отправить его,
затем переходить к следующему. Не требуется token-by-token TTS.

## Конфигурация

``` yaml
tts:
  provider: silero
  model: v5_6_ru
  voice: xenia
  sample_rate: 24000
  max_text_chars: 1200
  sentence_chunking: true
  fallback_provider: piper
```

Fallback включать только если модель и её лицензия проверены и реально
установлены.

## Тесты и критерии

-   русские фразы и числа;
-   длинный текст;
-   empty text;
-   invalid voice;
-   timeout;
-   output sample rate metadata;
-   streaming chunks order;
-   interruption/cancel;
-   peak RSS;
-   лицензия выбранной модели документирована.

В README указать выбранный голос, модель, лицензию и результаты
benchmark.
