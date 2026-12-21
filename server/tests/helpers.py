"""Общее для тестов сервера: настройки, фиктивный транспорт, Opus-пакеты."""

from __future__ import annotations

import json
import math
import struct

from protocol import ClientHello
from server.core.config import Settings
from server.protocol.opus import OpusEncoder

TOKEN = "test-token"
SID = "sess-0001"


def settings(**kw) -> Settings:
    base = dict(auth_token=TOKEN, tts_realtime=False, hello_timeout_s=2.0)
    base.update(kw)
    return Settings(**base)


def hello_dict(mcp: bool = False, **audio) -> dict:
    params = {"format": "opus", "sample_rate": 16000, "channels": 1, "frame_duration": 60}
    params.update(audio)
    return {"type": "hello", "version": 1, "features": {"mcp": mcp, "aec": False},
            "transport": "websocket", "audio_params": params}


def headers(**over) -> dict:
    h = {"Authorization": f"Bearer {TOKEN}", "Protocol-Version": "1", "Device-Id": "dev-1",
         "Client-Id": "cli-1"}
    h.update(over)
    return {k: v for k, v in h.items() if v is not None}


def speech_packets(n: int) -> list[bytes]:
    """n настоящих Opus-пакетов 16 кГц / 60 мс (тон)."""
    enc = OpusEncoder(16000, 60)
    out = []
    for k in range(n):
        pcm = b"".join(struct.pack("<h", int(6000 * math.sin((k * 960 + i) / 8)))
                       for i in range(960))
        out.append(enc.encode(pcm))
    enc.close()
    return out


def listen(state: str, sid: str = SID, **kw) -> str:
    d = {"session_id": sid, "type": "listen", "state": state}
    d.update(kw)
    return json.dumps(d)


class FakeTransport:
    def __init__(self) -> None:
        self.texts: list[dict] = []
        self.audio: list[bytes] = []
        self.order: list[str] = []   # "type[:state]" и "audio"

    async def send_text(self, text: str) -> None:
        d = json.loads(text)
        self.texts.append(d)
        self.order.append(d["type"] + (":" + d["state"] if "state" in d else ""))

    async def send_bytes(self, data: bytes) -> None:
        self.audio.append(data)
        if not self.order or self.order[-1] != "audio":
            self.order.append("audio")


def client_hello(mcp: bool = False) -> ClientHello:
    from protocol import Direction, decode
    return decode(json.dumps(hello_dict(mcp)), Direction.CLIENT_TO_SERVER)
