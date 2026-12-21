"""Буфер одного предложения и общий для процесса кэш статичных ответов."""

from __future__ import annotations

import asyncio
import json
import logging
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from protocol.audio import DOWNLINK_SAMPLE_RATE

MAX_PCM = 60 * DOWNLINK_SAMPLE_RATE * 2
WARM_READY_TIMEOUT_S = 120
WARM_RETRY_S = 1
log = logging.getLogger("server")


@dataclass
class _Pending:
    task: asyncio.Task[bytes]
    waiters: int = 0


class SpeechCache:
    def __init__(self, budget: int, profile: str, phrases: tuple[str, ...]) -> None:
        self.budget = budget
        self.profile = profile
        self.phrases = phrases
        self._data: OrderedDict[tuple, bytes] = OrderedDict()
        self._pending: dict[tuple, _Pending] = {}
        self.size = self.hits = self.misses = 0

    def stats(self) -> dict[str, int]:
        return {"bytes": self.size, "entries": len(self._data), "hits": self.hits, "misses": self.misses}

    def clear(self) -> None:
        self._data.clear()
        # Активные клиенты дождутся своего PCM, но не заполнят кэш после очистки.
        self._pending.clear()
        self.size = 0

    @staticmethod
    async def _synthesize(tts: Any, text: str) -> bytes:
        pcm = await tts.synthesize(text)
        if (tts.sample_rate != DOWNLINK_SAMPLE_RATE or not isinstance(pcm, bytes)
                or len(pcm) > MAX_PCM or len(pcm) % 2):
            raise ValueError("Неверный формат или размер PCM")
        return pcm

    async def get(self, tts: Any, text: str, mark: Callable[[str], None] | None) -> bytes:
        if not self.budget or not self.profile or text not in self.phrases:
            return await self._synthesize(tts, text)
        body = tts.request_body(text) if hasattr(tts, "request_body") else text
        key = (tts.name, self.profile, tts.sample_rate, text, json.dumps(body, sort_keys=True))
        if key in self._data:
            self._data.move_to_end(key)
            if mark is not None:
                self.hits += 1
                mark("cache_hit")
            return self._data[key]
        if mark is not None:
            self.misses += 1
            mark("cache_miss")

        # Прогрев и несколько диалогов могут одновременно запросить одну реакцию.
        pending = self._pending.get(key)
        if pending is None:
            pending = _Pending(asyncio.create_task(self._synthesize(tts, text)))
            self._pending[key] = pending
        pending.waiters += 1
        try:
            pcm = await asyncio.shield(pending.task)
            if self._pending.get(key) is pending:
                del self._pending[key]
                self._store(key, pcm)
            return pcm
        finally:
            pending.waiters -= 1
            if pending.waiters == 0:
                if self._pending.get(key) is pending:
                    del self._pending[key]
                if not pending.task.done():
                    pending.task.cancel()
                    await asyncio.gather(pending.task, return_exceptions=True)

    def _store(self, key: tuple, pcm: bytes) -> None:
        if pcm and len(pcm) <= self.budget:
            while self.size + len(pcm) > self.budget:
                self.size -= len(self._data.popitem(last=False)[1])
            self._data[key] = pcm
            self.size += len(pcm)

    async def warm(self, tts: Any, timeout: float) -> None:
        if not self.budget or not self.profile:
            return
        try:
            # Контейнер TTS может ещё загружать модель при запуске API.
            async with asyncio.timeout(WARM_READY_TIMEOUT_S):
                while not await tts.ready():
                    await asyncio.sleep(WARM_RETRY_S)
            for text in self.phrases:
                await asyncio.wait_for(self.get(tts, text, None), timeout)
                await asyncio.sleep(0)
        except Exception as exc:
            # При отказе синтеза оставляем повторную попытку штатному запросу.
            log.warning("Прогрев кэша TTS остановлен (%s)", type(exc).__name__)


async def prepared(
    source: AsyncIterator, synthesize: Callable[[str], Awaitable[bytes]], prefetch: bool
) -> AsyncIterator:
    """Чтение следующей фразы и её синтез идут одновременно с отправкой текущей."""

    async def take():
        item = await anext(source, None)
        # Источник может перехватить отмену и вернуть запоздалый фрагмент.
        if asyncio.current_task().cancelling():
            raise asyncio.CancelledError
        if item is None:
            return None
        return (*item, await synthesize(item[2]))

    pending = None
    try:
        while True:
            current = await pending if pending is not None else await take()
            if current is None:
                return
            pending = asyncio.create_task(take()) if prefetch else None
            yield current
            del current
    finally:
        if pending is not None:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
