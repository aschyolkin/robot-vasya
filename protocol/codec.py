"""Разбор и сборка JSON text frames с проверкой полей и лимитов.

decode() бросает ProtocolError на битый JSON, превышение лимитов, неверные поля и известный тип
в чужом направлении. Неизвестный type (system, notify, ...) — не ошибка: возвращается Unknown,
получатель пишет warning и игнорирует (как upstream).
"""

from __future__ import annotations

import json
import re
from typing import Any

from .animation import validate_direction
from .audio import (ALLOWED_FRAME_MS, ALLOWED_SAMPLE_RATES, AUDIO_FORMAT, CHANNELS,
                    PROTOCOL_VERSION, TRANSPORT)
from .messages import (C2S_TYPES, S2C_TYPES, Abort, Alert, AudioParams, ClientHello, Custom,
                       Direction, Listen, ListenMode, ListenState, Llm, Mcp, Message,
                       ServerHello, Stt, Tts, TtsState, Unknown)

MAX_JSON_BYTES = 64 * 1024      # tools/list с описаниями — самое крупное сообщение
MAX_TEXT_CHARS = 2_000          # stt, tts.sentence_start, alert.message
MAX_SHORT_CHARS = 64            # emotion, reason, status, llm.text, wake word
MAX_TYPE_CHARS = 32
SESSION_ID_RE = re.compile(r"[A-Za-z0-9._:-]{0,128}")
# upstream вставляет session_id в JSON конкатенацией строк без экранирования — поэтому только
# безопасные символы.


class ProtocolError(ValueError):
    """Сообщение нарушает протокол. Текст ошибки безопасно логировать (без содержимого)."""


def encode(message: Message) -> str:
    """Сообщение -> компактная JSON-строка (UTF-8 без \\u-экранирования кириллицы)."""
    text = json.dumps(message.to_dict(), ensure_ascii=False, separators=(",", ":"))
    if len(text.encode("utf-8")) > MAX_JSON_BYTES:
        raise ProtocolError(f"сообщение {message.type} больше {MAX_JSON_BYTES} байт")
    return text


def decode(raw: str | bytes, direction: Direction) -> Message:
    """JSON text frame -> сообщение. direction — кто отправил (c2s: клиент -> сервер)."""
    size = len(raw) if isinstance(raw, bytes) else len(raw.encode("utf-8"))
    if size > MAX_JSON_BYTES:
        raise ProtocolError(f"text frame {size} байт > {MAX_JSON_BYTES}")
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ProtocolError(f"битый JSON: {exc.__class__.__name__}") from None
    return from_dict(data, direction)


def from_dict(data: Any, direction: Direction) -> Message:
    if not isinstance(data, dict):
        raise ProtocolError("корень JSON — не объект")
    mtype = data.get("type")
    if not isinstance(mtype, str) or not mtype:
        raise ProtocolError("нет поля type")
    if len(mtype) > MAX_TYPE_CHARS:
        raise ProtocolError("слишком длинный type")

    allowed = C2S_TYPES if direction is Direction.CLIENT_TO_SERVER else S2C_TYPES
    if mtype not in C2S_TYPES | S2C_TYPES:
        return Unknown(type=mtype, raw=data)
    if mtype not in allowed:
        raise ProtocolError(f"type {mtype} не допускается в направлении {direction.value}")

    if mtype == "hello":
        return _client_hello(data) if direction is Direction.CLIENT_TO_SERVER else _server_hello(data)
    sid = _session_id(data)
    if mtype == "listen":
        state = _enum(ListenState, data, "state")
        mode = _enum(ListenMode, data, "mode", required=state is ListenState.START)
        text = _str(data, "text", MAX_SHORT_CHARS, required=state is ListenState.DETECT)
        return Listen(sid, state, mode if state is ListenState.START else None,
                      text if state is ListenState.DETECT else None)
    if mtype == "abort":
        return Abort(sid, _str(data, "reason", MAX_SHORT_CHARS, required=False))
    if mtype == "stt":
        return Stt(sid, _str(data, "text", MAX_TEXT_CHARS))
    if mtype == "llm":
        return Llm(sid, _str(data, "emotion", MAX_SHORT_CHARS),
                   _str(data, "text", MAX_SHORT_CHARS, required=False))
    if mtype == "tts":
        state = _enum(TtsState, data, "state")
        is_sentence = state is TtsState.SENTENCE_START
        text = _str(data, "text", MAX_TEXT_CHARS, required=is_sentence)
        hint = validate_direction(data.get("direction")) if is_sentence else None
        interrupted = state is TtsState.STOP and data.get("interrupted") is True
        return Tts(sid, state, text if is_sentence else None, hint, interrupted)
    if mtype == "alert":
        return Alert(sid, _str(data, "status", MAX_SHORT_CHARS),
                     _str(data, "message", MAX_TEXT_CHARS),
                     _str(data, "emotion", MAX_SHORT_CHARS))
    if mtype == "mcp":
        return Mcp(sid, _obj(data, "payload"))
    if mtype == "custom":
        return Custom(sid, _obj(data, "payload"))
    raise AssertionError(mtype)  # все типы из C2S/S2C разобраны выше


# --- поля ---------------------------------------------------------------------------------

def _session_id(data: dict[str, Any]) -> str:
    sid = data.get("session_id", "")
    if not isinstance(sid, str) or not SESSION_ID_RE.fullmatch(sid):
        raise ProtocolError("неверный session_id")
    return sid


def _str(data: dict[str, Any], key: str, max_len: int, *, required: bool = True) -> str | None:
    value = data.get(key)
    if value is None:
        if required:
            raise ProtocolError(f"нет поля {key}")
        return None
    if not isinstance(value, str):
        raise ProtocolError(f"поле {key} — не строка")
    if len(value) > max_len:
        raise ProtocolError(f"поле {key} длиннее {max_len}")
    return value


def _int(data: dict[str, Any], key: str) -> int:
    value = data.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ProtocolError(f"поле {key} — не целое")
    return value


def _obj(data: dict[str, Any], key: str) -> dict[str, Any]:
    value = data.get(key)
    if not isinstance(value, dict):
        raise ProtocolError(f"поле {key} — не объект")
    return value


def _enum(cls, data: dict[str, Any], key: str, *, required: bool = True):
    value = data.get(key)
    if value is None:
        if required:
            raise ProtocolError(f"нет поля {key}")
        return None
    try:
        return cls(value)
    except ValueError:
        raise ProtocolError(f"неверное значение {key}") from None


def _transport(data: dict[str, Any]) -> str:
    if data.get("transport") != TRANSPORT:
        raise ProtocolError("transport должен быть websocket")
    return TRANSPORT


def _audio_params(data: dict[str, Any]) -> AudioParams:
    ap = _obj(data, "audio_params")
    if ap.get("format") != AUDIO_FORMAT:
        raise ProtocolError("audio_params.format должен быть opus")
    rate = _int(ap, "sample_rate")
    if rate not in ALLOWED_SAMPLE_RATES:
        raise ProtocolError("недопустимый sample_rate")
    channels = _int(ap, "channels")
    if channels != CHANNELS:
        raise ProtocolError("поддерживается только mono")
    frame = _int(ap, "frame_duration")
    if frame not in ALLOWED_FRAME_MS:
        raise ProtocolError("недопустимый frame_duration")
    return AudioParams(sample_rate=rate, frame_duration=frame, channels=channels)


def _client_hello(data: dict[str, Any]) -> ClientHello:
    if _int(data, "version") != PROTOCOL_VERSION:
        raise ProtocolError("поддерживается только protocol version 1")
    features = data.get("features", {})
    if not isinstance(features, dict) or len(features) > 16 or not all(
            isinstance(k, str) and isinstance(v, bool) for k, v in features.items()):
        raise ProtocolError("неверное поле features")
    return ClientHello(audio_params=_audio_params(data), features=dict(features),
                       transport=_transport(data))


def _server_hello(data: dict[str, Any]) -> ServerHello:
    transport = _transport(data)
    sid = _session_id(data)
    if not sid:
        raise ProtocolError("server hello без session_id")
    return ServerHello(session_id=sid, audio_params=_audio_params(data), transport=transport)
