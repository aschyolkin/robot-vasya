"""libopus для сервера — общий модуль ../../protocol/opus.py (одна реализация с клиентом)."""

from protocol.opus import OpusDecoder, OpusEncoder, OpusError, available

__all__ = ["OpusDecoder", "OpusEncoder", "OpusError", "available"]
