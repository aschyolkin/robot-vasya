# Client, этап 2. ALSA capture/playback и Opus codec

## Цель

Реализовать аудиотракт S905 для XiaoZhi Protocol v1. На устройстве не
выполнять STT/TTS. Клиент захватывает PCM, кодирует Opus и отправляет
binary WebSocket frames; downlink Opus декодируется и воспроизводится.

## Диагностика ALSA

Выполнить:

``` bash
uname -m
cat /etc/os-release
arecord -l
arecord -L
aplay -l
aplay -L
```

Записать и воспроизвести тест:

``` bash
arecord -D plughw:1,0 -f S16_LE -r 16000 -c 1 -d 5 /tmp/mic-test.wav
aplay /tmp/mic-test.wav
```

Заменить `plughw:1,0` на фактическое устройство. Не хардкодить card
number.

## AudioCapture

Интерфейс: - `start()`; - `read_pcm_frames()`; - `stop()`; - `close()`.

Uplink PCM: - signed 16-bit little-endian; - mono; - 16 kHz; - frame
duration 60 ms initially; - 960 samples per channel per frame.

Не накапливать длинные записи. Capture выдаёт ровно один PCM frame за
раз или bounded queue.

## Opus

Использовать libopus (native library) через проверенную Python
binding/ctypes/cffi. Не делать ffmpeg обязательной зависимостью.

Encoder: - 16 kHz; - mono; - application VOIP; - bitrate configurable
(стартово 20--24 kbps); - frame size соответствует negotiated
frame_duration.

Каждый encoded Opus packet отправляется как отдельный WebSocket binary
frame без заголовка (Protocol v1).

Decoder: - downlink 24 kHz mono; - декодировать каждый binary packet; -
выводить PCM в ALSA playback; - если аппаратный playback поддерживает
другой sample rate, выполнить лёгкий ресемплинг на клиенте.

Состояние Opus encoder/decoder сохранять между кадрами одной сессии;
сбрасывать при закрытии/пересоздании аудиоканала.

## AudioPlayback

-   принимать decoded PCM через bounded queue;
-   не блокировать UI;
-   поддержать остановку по abort;
-   при disconnect очищать очередь;
-   не допускать роста памяти при медленном playback.

## Half-duplex MVP

Во время `tts state=start`: - остановить или приостановить mic
capture; - не отправлять собственную речь в STT; - продолжить capture
после `tts state=stop`, если режим auto; - в manual mode ждать
следующего listen_start.

AEC не реализовывать без аппаратной поддержки и отдельного тестирования.

## Конфигурация

``` yaml
audio:
  capture_device: default
  playback_device: default
  uplink_sample_rate: 16000
  downlink_sample_rate: 24000
  channels: 1
  frame_duration_ms: 60
  opus_bitrate: 24000
  input_format: S16_LE
```

## Тесты

-   ALSA record/playback;
-   Opus encode/decode roundtrip;
-   frame boundaries;
-   packet loss simulation (не обязательно в WebSocket TCP, но codec
    recovery);
-   длительная передача 10 минут;
-   USB unplug/replug;
-   stop playback;
-   RSS и CPU на S905.

## Критерии приёмки

-   Client генерирует raw Opus packets v1.
-   Server test harness может декодировать их.
-   Client декодирует серверный Opus.
-   Нет утечки PCM/Opus очередей.
-   Лицо продолжает работать во время аудио.
