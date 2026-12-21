"""Общий пакет протокола «Вася» (клиент S905 <-> сервер FastAPI).

Поднабор XiaoZhi WebSocket v1. Без внешних зависимостей. Сверка с upstream — UPSTREAM.md.
"""

from .audio import (DEFAULT_FRAME_MS, DOWNLINK_SAMPLE_RATE, MAX_OPUS_PACKET_BYTES,
                    PROTOCOL_VERSION, UPLINK_SAMPLE_RATE)
from .codec import MAX_JSON_BYTES, ProtocolError, decode, encode, from_dict
from .messages import (Abort, Alert, AudioParams, ClientHello, Custom, Direction, Listen,
                       ListenMode, ListenState, Llm, Mcp, Message, ServerHello, Stt, Tts,
                       TtsState, Unknown)
from .states import AssistantState, Event, InvalidTransition, event_for, transition

__all__ = [
    "Abort", "Alert", "AssistantState", "AudioParams", "ClientHello", "Custom",
    "DEFAULT_FRAME_MS", "DOWNLINK_SAMPLE_RATE", "Direction", "Event", "InvalidTransition",
    "Listen", "ListenMode", "ListenState", "Llm", "MAX_JSON_BYTES", "MAX_OPUS_PACKET_BYTES",
    "Mcp", "Message", "PROTOCOL_VERSION", "ProtocolError", "ServerHello", "Stt", "Tts",
    "TtsState", "UPLINK_SAMPLE_RATE", "Unknown", "decode", "encode", "event_for", "from_dict",
    "transition",
]
