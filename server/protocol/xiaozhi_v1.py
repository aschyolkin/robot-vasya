"""Handshake поднабора XiaoZhi WebSocket v1 на стороне сервера.

1. HTTP-заголовки (до accept): Authorization: Bearer, Protocol-Version: 1, Device-Id, Client-Id.
2. Первый text frame — client hello: transport=websocket, format=opus, 16 кГц mono,
   frame_duration из ALLOWED_FRAME_MS. Ответ — server hello с session_id и downlink 24 кГц.
Сообщения разбирает общий пакет `protocol` (../protocol) — те же модели, что у клиента.
"""

from __future__ import annotations

import hmac
import re
from dataclasses import dataclass
from typing import Mapping

from protocol import (AudioParams, ClientHello, Direction, ProtocolError, ServerHello, decode)
from protocol.audio import DOWNLINK_SAMPLE_RATE, PROTOCOL_VERSION, UPLINK_SAMPLE_RATE

ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,64}")

# коды закрытия WebSocket (RFC 6455 + 4xxx — свои)
CLOSE_NORMAL = 1000
CLOSE_PROTOCOL_ERROR = 1002
CLOSE_BAD_DATA = 1007           # битые Opus-пакеты
CLOSE_POLICY = 1008             # превышены лимиты (частота/размер)
CLOSE_TOO_BIG = 1009
CLOSE_INTERNAL = 1011
CLOSE_HELLO_TIMEOUT = 4001
CLOSE_REPLACED = 4002           # то же устройство подключилось заново


class HandshakeError(Exception):
    """Отказ на этапе рукопожатия. http_status — для отказа до accept, иначе close_code."""

    def __init__(self, reason: str, *, http_status: int = 400,
                 close_code: int = CLOSE_PROTOCOL_ERROR) -> None:
        super().__init__(reason)
        self.reason = reason
        self.http_status = http_status
        self.close_code = close_code


@dataclass(frozen=True)
class DeviceHeaders:
    device_id: str
    client_id: str


def check_headers(headers: Mapping[str, str], token: str) -> DeviceHeaders:
    """Проверка заголовков до accept. Токен сравнивается за постоянное время."""
    if not token:
        raise HandshakeError("сервер без VASYA_AUTH_TOKEN не принимает устройства", http_status=503)
    auth = headers.get("authorization", "")
    scheme, _, value = auth.partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(value.strip().encode(),
                                                             token.encode()):
        raise HandshakeError("неверный токен", http_status=401)
    if headers.get("protocol-version", "") != str(PROTOCOL_VERSION):
        raise HandshakeError("поддерживается только Protocol-Version: 1")
    ids = []
    for name in ("device-id", "client-id"):
        value = headers.get(name, "")
        if not ID_RE.fullmatch(value):
            raise HandshakeError(f"неверный заголовок {name}")
        ids.append(value)
    return DeviceHeaders(*ids)


def parse_client_hello(raw: str) -> ClientHello:
    """Первый text frame -> ClientHello с проверкой аудиопараметров MVP."""
    try:
        msg = decode(raw, Direction.CLIENT_TO_SERVER)
    except ProtocolError as exc:
        raise HandshakeError(f"hello: {exc}") from None
    if not isinstance(msg, ClientHello):
        raise HandshakeError("первым сообщением должен быть hello")
    if msg.audio_params.sample_rate != UPLINK_SAMPLE_RATE:
        raise HandshakeError(f"uplink sample_rate должен быть {UPLINK_SAMPLE_RATE}")
    return msg


def server_hello(session_id: str, client: ClientHello) -> ServerHello:
    return ServerHello(session_id=session_id, audio_params=AudioParams(
        sample_rate=DOWNLINK_SAMPLE_RATE, frame_duration=client.audio_params.frame_duration))
