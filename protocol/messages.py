"""JSON-сообщения поднабора XiaoZhi WebSocket v1 (см. ../docs/tz/protocol, UPSTREAM.md).

Модели — неизменяемые dataclasses без внешних зависимостей: один код для клиента (S905)
и сервера. Разбор и проверка — в codec.py.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Union

from .animation import validate_direction
from .audio import (AUDIO_FORMAT, CHANNELS, DEFAULT_FRAME_MS, DOWNLINK_SAMPLE_RATE,
                    PROTOCOL_VERSION, TRANSPORT, UPLINK_SAMPLE_RATE)


class Direction(str, Enum):
    CLIENT_TO_SERVER = "c2s"
    SERVER_TO_CLIENT = "s2c"


class ListenState(str, Enum):
    START = "start"
    STOP = "stop"
    DETECT = "detect"


class ListenMode(str, Enum):
    MANUAL = "manual"
    AUTO = "auto"
    REALTIME = "realtime"  # не используется в MVP


class TtsState(str, Enum):
    START = "start"
    SENTENCE_START = "sentence_start"
    STOP = "stop"


@dataclass(frozen=True)
class AudioParams:
    sample_rate: int
    frame_duration: int = DEFAULT_FRAME_MS
    channels: int = CHANNELS
    format: str = AUDIO_FORMAT

    def to_dict(self) -> dict[str, Any]:
        return {"format": self.format, "sample_rate": self.sample_rate,
                "channels": self.channels, "frame_duration": self.frame_duration}


@dataclass(frozen=True)
class ClientHello:
    audio_params: AudioParams = field(default_factory=lambda: AudioParams(UPLINK_SAMPLE_RATE))
    features: dict[str, bool] = field(default_factory=lambda: {"mcp": True, "aec": False})
    version: int = PROTOCOL_VERSION
    transport: str = TRANSPORT
    type: str = field(default="hello", init=False)

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, "version": self.version, "features": dict(self.features),
                "transport": self.transport, "audio_params": self.audio_params.to_dict()}


@dataclass(frozen=True)
class ServerHello:
    session_id: str
    audio_params: AudioParams = field(default_factory=lambda: AudioParams(DOWNLINK_SAMPLE_RATE))
    transport: str = TRANSPORT
    type: str = field(default="hello", init=False)

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, "transport": self.transport, "session_id": self.session_id,
                "audio_params": self.audio_params.to_dict()}


@dataclass(frozen=True)
class Listen:
    session_id: str
    state: ListenState
    mode: ListenMode | None = None   # обязателен для start
    text: str | None = None          # слово активации для detect
    type: str = field(default="listen", init=False)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"session_id": self.session_id, "type": self.type,
                             "state": self.state.value}
        if self.mode is not None:
            d["mode"] = self.mode.value
        if self.text is not None:
            d["text"] = self.text
        return d


@dataclass(frozen=True)
class Abort:
    session_id: str
    reason: str | None = None
    type: str = field(default="abort", init=False)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"session_id": self.session_id, "type": self.type}
        if self.reason is not None:
            d["reason"] = self.reason
        return d


@dataclass(frozen=True)
class Stt:
    session_id: str
    text: str
    type: str = field(default="stt", init=False)

    def to_dict(self) -> dict[str, Any]:
        return {"session_id": self.session_id, "type": self.type, "text": self.text}


@dataclass(frozen=True)
class Llm:
    session_id: str
    emotion: str
    text: str | None = None   # в upstream — эмодзи; полный ответ сюда не класть
    type: str = field(default="llm", init=False)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"session_id": self.session_id, "type": self.type,
                             "emotion": self.emotion}
        if self.text is not None:
            d["text"] = self.text
        return d


@dataclass(frozen=True)
class Tts:
    session_id: str
    state: TtsState
    text: str | None = None   # только для sentence_start
    direction: dict[str, Any] | None = None
    interrupted: bool = False
    type: str = field(default="tts", init=False)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"session_id": self.session_id, "type": self.type,
                             "state": self.state.value}
        if self.text is not None:
            d["text"] = self.text
        if self.state is TtsState.SENTENCE_START and self.direction is not None:
            direction = validate_direction(self.direction)
            if direction is not None:
                d["direction"] = direction
        if self.state is TtsState.STOP and self.interrupted is True:
            d["interrupted"] = True
        return d


@dataclass(frozen=True)
class Alert:
    session_id: str
    status: str
    message: str
    emotion: str
    type: str = field(default="alert", init=False)

    def to_dict(self) -> dict[str, Any]:
        return {"session_id": self.session_id, "type": self.type, "status": self.status,
                "message": self.message, "emotion": self.emotion}


@dataclass(frozen=True)
class Mcp:
    session_id: str
    payload: dict[str, Any]   # JSON-RPC 2.0, проверяется в mcp.py
    type: str = field(default="mcp", init=False)

    def to_dict(self) -> dict[str, Any]:
        return {"session_id": self.session_id, "type": self.type, "payload": self.payload}


@dataclass(frozen=True)
class Custom:
    session_id: str
    payload: dict[str, Any]   # {"namespace": "jarvis", "event": ...}
    type: str = field(default="custom", init=False)

    @property
    def namespace(self) -> str | None:
        ns = self.payload.get("namespace")
        return ns if isinstance(ns, str) else None

    @property
    def event(self) -> str | None:
        ev = self.payload.get("event")
        return ev if isinstance(ev, str) else None

    def to_dict(self) -> dict[str, Any]:
        return {"session_id": self.session_id, "type": self.type, "payload": self.payload}


@dataclass(frozen=True)
class Unknown:
    """Сообщение с неизвестным или неподдерживаемым type (system, notify, ...).

    Не ошибка протокола: получатель пишет warning и игнорирует его.
    """
    type: str
    raw: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return dict(self.raw)


Message = Union[ClientHello, ServerHello, Listen, Abort, Stt, Llm, Tts, Alert, Mcp, Custom, Unknown]

# Какие типы допустимы в каком направлении (hello — в обоих, но с разной схемой).
C2S_TYPES = frozenset({"hello", "listen", "abort", "mcp", "custom"})
S2C_TYPES = frozenset({"hello", "stt", "llm", "tts", "alert", "mcp", "custom"})
