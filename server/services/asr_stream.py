"""Жизненный цикл распознавания одной реплики, независимо от логики диалога."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Protocol

from protocol.audio import UPLINK_SAMPLE_RATE

from .providers import AsrProvider
from .vad import Vad


class WakeDetector(Protocol):
    def accept(self, pcm: bytes) -> bool: ...
    def reset(self) -> None: ...


class AudioStream(Protocol):
    @property
    def endpoint_hint(self) -> bool: ...
    def feed(self, pcm: bytes) -> None: ...
    def end(self) -> None: ...
    async def result(self) -> str: ...
    def cancel(self) -> None: ...


@dataclass
class Utterance:
    asr: AsrProvider
    pcm: bytes
    stream: AudioStream | None = None
    _pending: set[AudioStream] = field(default_factory=set, repr=False)
    _used: bool = False
    wake_hits: dict[str, bool] = field(default_factory=dict)

    def cancel(self) -> None:
        self._used = True
        if self.stream is not None:
            self._pending.discard(self.stream)
            self.stream.cancel()

    async def transcribe(self) -> str:
        if self._used:
            raise RuntimeError("Utterance already consumed")
        self._used = True
        if not self.pcm:
            self.cancel()
            return ""
        if self.stream is not None:
            self._pending.discard(self.stream)
            try:
                return await self.stream.result()
            except asyncio.CancelledError:
                self.cancel()
                raise
            except Exception:
                # Один повтор до передачи текста контроллеру. Ошибки recording идут наружу.
                self.stream.cancel()
        return await self.asr.transcribe(self.pcm, UPLINK_SAMPLE_RATE)


class SpeechInput:
    def __init__(self, asr: AsrProvider, *, pre_roll_ms: int = 1000,
                 detector: WakeDetector | None = None) -> None:
        if not 0 < pre_roll_ms <= 4000:
            raise ValueError("Invalid ASR pre-roll")
        self.asr = asr
        self._live = getattr(asr, "mode", None) == "live"
        self._keep = UPLINK_SAMPLE_RATE * 2 * pre_roll_ms // 1000
        self._ring = bytearray()
        self._detector = detector
        self._activated = False
        self._stream: AudioStream | None = None
        self._pending: set[AudioStream] = set()

    def observe(self, pcm: bytes) -> None:
        """Сохраняет начало возможного перебивания без обращения к ASR."""
        if self._live:
            self._ring.extend(pcm)
            del self._ring[:-self._keep]

    def feed(self, pcm: bytes) -> None:
        """Кнопка или уже обнаруженная речь."""
        if not self._live or not pcm:
            return
        if self._stream is None:
            self._stream = self.asr.open_stream()
        self._stream.feed(pcm)

    def finish(self, pcm: bytes) -> Utterance:
        utterance = Utterance(self.asr, pcm, self._stream, self._pending)
        if self._stream is not None:
            self._pending.add(self._stream)
            self._stream.end()
        self._stream = None
        self._clear()
        return utterance

    def accept(self, vad: Vad, pcm: bytes, *, require_wake: bool = True) -> list[Utterance]:
        if hasattr(vad, "endpoint_hint"):
            vad.endpoint_hint = self._stream is not None and self._stream.endpoint_hint
        segments = vad.accept(pcm)
        if (self._detector is None or (not require_wake and (vad.speech or segments))
                or (not self._activated and self._detector.accept(pcm))):
            self._activated = True
        if self._stream is not None:
            self.feed(pcm)
        elif self._live:
            self.observe(pcm)
            if self._activated and vad.speech and not segments:
                self.feed(bytes(self._ring))
                self._ring.clear()
        if segments and not self._activated:
            # Пропуск посторонней фразы не должен отменять предыдущие в очереди.
            self._clear()
            return []
        return [self.finish(segment) for segment in segments]

    def _clear(self) -> None:
        self._ring.clear()
        self._activated = False
        if self._detector is not None:
            self._detector.reset()

    def reset(self) -> None:
        for stream in self._pending:
            stream.cancel()
        self._pending.clear()
        if self._stream is not None:
            self._stream.cancel()
            self._stream = None
        self._clear()
