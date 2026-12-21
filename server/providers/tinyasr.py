"""Распознавание PCM16 через закрытый WebSocket-сервис TinyASR."""

from __future__ import annotations

import asyncio
import io
import json
import struct
import time
import wave

from websockets.asyncio.client import connect

from protocol.audio import UPLINK_SAMPLE_RATE

PROBE_TIMEOUT_S = 1.5  # бюджет всего HTTP healthcheck - 3 с
PROBE_GRACE_S = 10
MAX_CHARS = 2000
END = '{"type":"end"}'


def streaming_wav_header() -> bytes:
    """RIFF и data неизвестной длины для ffmpeg pipe:0."""
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 0xffffffff, b"WAVE", b"fmt ",
                       16, 1, 1, UPLINK_SAMPLE_RATE, UPLINK_SAMPLE_RATE * 2, 2, 16,
                       b"data", 0xffffffff)


class TinyAsr:
    name = "tinyasr"

    def __init__(self, url: str, timeout_s: float = 30.0, *, mode: str = "recording") -> None:
        if mode not in ("recording", "live"):
            raise ValueError("Invalid TinyASR mode")
        self.url = url
        self.timeout_s = timeout_s
        self.mode = mode
        self._last_success = float("-inf")

    async def _start(self, ws, mode: str) -> None:
        header = {"engine": self.name, "language": "ru", "mode": mode}
        if mode != "probe":
            header["mime"] = "audio/wav"
        await ws.send(json.dumps(header))
        if json.loads(await ws.recv()) != {"type": "ready"}:
            raise RuntimeError("TinyASR unavailable")

    async def _request(self, audio: bytes | None) -> str:
        async with asyncio.timeout(self.timeout_s):
            async with connect(self.url, proxy=None, close_timeout=1, compression=None) as ws:
                await self._start(ws, "probe" if audio is None else "recording")
                if audio is None:
                    return ""
                for offset in range(0, len(audio), 512 * 1024):
                    await ws.send(audio[offset:offset + 512 * 1024])
                await ws.send(END)
                result = json.loads(await ws.recv())
                if (not isinstance(result, dict) or result.get("type") != "done"
                        or not isinstance(result.get("segments"), list)):
                    raise RuntimeError("Invalid TinyASR response")
                parts = []
                for segment in result["segments"]:
                    if not isinstance(segment, dict) or not isinstance(segment.get("text"), str):
                        raise RuntimeError("Invalid TinyASR segment")
                    if text := segment["text"].strip():
                        parts.append(text)
                return " ".join(parts)[:MAX_CHARS]

    async def transcribe(self, pcm: bytes, sample_rate: int) -> str:
        """Готовая фраза, в том числе единственное повторение при обрыве live."""
        if sample_rate != UPLINK_SAMPLE_RATE or len(pcm) % 2:
            raise ValueError("Expected PCM16 mono 16 kHz")
        if not pcm:
            return ""
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wav:
            wav.setparams((1, 2, sample_rate, 0, "NONE", ""))
            wav.writeframes(pcm)
        text = await self._request(buf.getvalue())
        self._last_success = time.monotonic()
        return text

    def open_stream(self) -> TinyStream:
        return TinyStream(self)

    async def ready(self) -> bool:
        try:
            async with asyncio.timeout(PROBE_TIMEOUT_S):
                await self._request(None)
            self._last_success = time.monotonic()
            return True
        except TimeoutError:
            # Пропущенная проверка не продлевает срок доверия.
            return time.monotonic() - self._last_success <= PROBE_GRACE_S
        except Exception:
            self._last_success = float("-inf")
            return False

    async def close(self) -> None:
        # Каждый запрос и поток владеет своим сокетом.
        pass


class TinyStream:
    """Один поток на реплику. Единственный результат возвращается после end и done."""

    def __init__(self, asr: TinyAsr) -> None:
        self._asr = asr
        self._queue: asyncio.Queue[bytes | None] = asyncio.Queue(65)
        self._deadline: asyncio.Timeout | None = None
        self._ended = False
        self._end_sent = False
        self._overflow = False
        self._hint = False
        self._task = asyncio.create_task(self._run(), name="tinyasr-live")
        # Поток мог завершиться раньше, чем контроллер принял или отбросил фразу.
        self._task.add_done_callback(lambda task: None if task.cancelled() else task.exception())

    @property
    def endpoint_hint(self) -> bool:
        return self._hint and not self._task.done() and not self._overflow

    def feed(self, pcm: bytes) -> None:
        if self._ended:
            raise RuntimeError("TinyASR stream ended")
        if self._task.done() or self._overflow or not pcm:
            return
        if len(pcm) % 2:
            raise ValueError("Expected PCM16")
        if self._queue.qsize() >= 64 or len(pcm) > 128 * 1024:
            self._overflow = True
            self._task.cancel()
            return
        self._queue.put_nowait(pcm)

    def end(self) -> None:
        if not self._ended:
            self._ended = True
            if self._deadline is not None and not self._deadline.expired():
                self._deadline.reschedule(asyncio.get_running_loop().time() + self._asr.timeout_s)
            self._queue.put_nowait(None)

    def cancel(self) -> None:
        self._task.cancel()

    async def result(self) -> str:
        if self._overflow:
            raise BufferError("TinyASR audio queue overflow")
        self.end()
        async with asyncio.timeout(self._asr.timeout_s):
            return await self._task

    async def _send(self, ws) -> None:
        await ws.send(streaming_wav_header())
        while True:
            async with asyncio.timeout(self._asr.timeout_s):
                chunk = await self._queue.get()
                if chunk is None:
                    self._end_sent = True
                    await ws.send(END)
                    return
                await ws.send(chunk)

    async def _receive(self, ws) -> str:
        text = ""
        while True:
            event = json.loads(await ws.recv())
            if not isinstance(event, dict):
                raise RuntimeError("Invalid TinyASR event")
            kind = event.get("type")
            if kind == "done" and self._end_sent:
                return text
            if kind not in ("partial", "final") or not isinstance(event.get("text"), str):
                raise RuntimeError("Invalid TinyASR event")
            if kind == "partial":
                self._hint = event.get("settling") is True
            else:
                self._hint = event.get("speechFinal") is True
                text = (text + " " + event["text"].strip()).strip()[:MAX_CHARS]

    async def _run(self) -> str:
        asr = self._asr
        async with connect(asr.url, proxy=None, open_timeout=asr.timeout_s,
                           close_timeout=1, compression=None) as ws:
            async with asyncio.timeout(asr.timeout_s):
                await asr._start(ws, "live")
            async with asyncio.timeout(asr.timeout_s if self._ended else None) as deadline:
                self._deadline = deadline
                try:
                    async with asyncio.TaskGroup() as group:
                        group.create_task(self._send(ws))
                        result = group.create_task(self._receive(ws))
                finally:
                    self._deadline = None
            asr._last_success = time.monotonic()
            return result.result()
