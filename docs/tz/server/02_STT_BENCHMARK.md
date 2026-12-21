# Server, этап 2. STT provider и benchmark русского языка

## Цель

Выбрать наиболее качественное и достаточно быстрое локальное
распознавание русской речи для домашнего сервера 16 ГБ RAM с неизвестным
CPU и AMD GPU.

Не выбирать движок только по популярности. Создать единый `ASRProvider`
interface и провести воспроизводимый benchmark.

## Интерфейс

`transcribe(audio_pcm_or_wav, language="ru") -> ASRResult`

ASRResult: - `text`; - `language`; - optional `segments`; -
`processing_seconds`; - `audio_duration_seconds`; - `provider`; -
`model_id`.

Ошибки: unavailable, timeout, invalid_audio, model_error.

## Кандидат A: whisper.cpp

Upstream: https://github.com/ggml-org/whisper.cpp

Проверить: - `small` quantized Q5/Q4 как основной quality candidate; -
`medium` quantized, если скорость и память позволяют; - `base` только
как быстрый baseline.

Запускать через `whisper-server`/HTTP или изолированный worker process.
Сверить актуальные CLI flags по `--help` установленной версии. Не
использовать непроверенные docker images.

GPU: - CPU baseline обязателен; - Vulkan попробовать при наличии
рабочего Vulkan driver; - ROCm/HIP только после определения точной GPU
`gfx` architecture и проверки официальной совместимости ROCm; - не
считать, что наличие AMD автоматически означает ROCm support.

Upstream whisper.cpp документирует CPU, Vulkan и AMD ROCm/HIP backends.
Проверить на хосте и внутри контейнера.

## Кандидат B: Sherpa-ONNX

Upstream: https://github.com/k2-fsa/sherpa-onnx

Проверить русские модели: - Zipformer Russian int8
(`sherpa-onnx-zipformer-ru-2025-04-20` или актуальная модель из
официального каталога); - small Zipformer Russian int8; - T-one Russian
streaming CTC как эксперимент для промежуточного текста (модель может
ожидать 8 kHz; проверять sample rate и ресемплинг).

Sherpa-ONNX поддерживает ASR, streaming/non-streaming, VAD и keyword
spotting. Проверить точные модельные конфиги и лицензии. Не считать, что
любая модель из каталога поддерживает истинный streaming режим.

## Режим MVP

Для первой версии: - VAD закрывает фразу; - один финальный utterance
передаётся в ASR; - сервер возвращает `stt` final; - не пытаться
имитировать partial transcript.

После benchmark можно добавить Sherpa streaming partial results, если UX
этого требует.

## Аудиоформат

Opus decoder выдаёт PCM signed 16-bit mono. Для Whisper обычно
подготовить 16 kHz mono WAV/PCM. Для моделей Sherpa следовать sample
rate, указанному в model card. Ресемплинг делать одним проверенным
backend.

## Русский benchmark dataset

Создать локальный набор из 30--50 фраз, произнесённых реальным
пользователем: - короткие команды; - длинные фразы; - имена/названия; -
числа, даты, адреса; - англицизмы и технические термины; - тихая речь; -
расстояние до микрофона; - умеренный бытовой шум.

Эталонный transcript подготовить вручную. Raw audio не коммитить в Git;
хранить локально с настройкой приватности.

## Метрики

Для каждого engine/model: - WER/CER; - real-time factor; - latency от
конца речи до final transcript; - peak RSS; - CPU usage; - GPU usage; -
устойчивость к шуму; - качество пунктуации/капитализации.

Провести минимум 3 прогона на одном и том же наборе. Зафиксировать
hardware, software versions, model quantization и параметры.

## Выбор

Основной provider выбирается по качеству русского языка при приемлемой
задержке. Если Whisper small выигрывает качество, но медленный, сравнить
Sherpa. Medium использовать только при достаточной производительности.

Не запускать Whisper и Sherpa одновременно в production по умолчанию.

## Конфигурация

``` yaml
asr:
  provider: whisper_cpp
  language: ru
  model: small-q5
  endpoint: http://whisper:8080
  timeout_seconds: 30
  max_audio_seconds: 30
  max_concurrent_jobs: 1
  partial_results: false
```

Имена моделей и endpoint корректировать после benchmark.

## Тесты и критерии

-   валидный/повреждённый WAV;
-   тишина;
-   слишком длинное аудио;
-   timeout;
-   concurrency limit;
-   30--50 русских фраз;
-   benchmark report сохранён.

В README явно указать выбранный engine/model и причины выбора.
