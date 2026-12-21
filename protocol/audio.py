"""Параметры аудио протокола v1 (raw Opus в каждом binary WebSocket frame)."""

from __future__ import annotations

PROTOCOL_VERSION = 1
TRANSPORT = "websocket"
AUDIO_FORMAT = "opus"
CHANNELS = 1

UPLINK_SAMPLE_RATE = 16_000     # микрофон приставки -> сервер
DOWNLINK_SAMPLE_RATE = 24_000   # TTS сервера -> приставка
DEFAULT_FRAME_MS = 60
ALLOWED_FRAME_MS = (20, 40, 60)
ALLOWED_SAMPLE_RATES = (8_000, 12_000, 16_000, 24_000, 48_000)  # частоты, которые умеет Opus

# Один Opus-пакет: до 1275 байт на 20 мс; 60 мс — до трёх кадров, с запасом.
MAX_OPUS_PACKET_BYTES = 4_000
# Верхняя граница частоты кадров с запасом на джиттер сети (60 мс -> ~17 кадров/с).
MAX_AUDIO_FRAMES_PER_SECOND = 60


def samples_per_frame(sample_rate: int, frame_ms: int) -> int:
    """Число PCM-сэмплов (на канал) в одном кадре."""
    return sample_rate * frame_ms // 1000
