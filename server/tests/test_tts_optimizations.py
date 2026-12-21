"""Границы PCM, отмена подготовки, совместный доступ к кэшу и прогрев API."""

import asyncio
import unittest
from unittest.mock import AsyncMock, call, patch

from server.api.main import create_app
from server.core.dialog_controller import CACHEABLE
from server.providers.mock import MockAsr, MockLlm, MockTts
from server.services.providers import Providers
from server.services.speech_output import MAX_PCM, SpeechCache, prepared
from server.tests.helpers import settings


class SpeechCacheTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tts = MockTts(0.06)
        self.phrase = CACHEABLE[0]
        self.cache = SpeechCache(8, "voice-a", (self.phrase,))
        self.events = []
        self.started, self.release = asyncio.Event(), asyncio.Event()
        self.tts.synthesize = AsyncMock(side_effect=self.blocked_synthesis)

    async def blocked_synthesis(self, text: str) -> bytes:
        self.started.set()
        await self.release.wait()
        return b"12"

    async def get(self) -> bytes:
        return await self.cache.get(self.tts, self.phrase, self.events.append)

    async def test_warm_waits_for_ready_and_shares_miss_with_dialog(self) -> None:
        self.tts.ready = AsyncMock(side_effect=[False, True])
        with patch("server.services.speech_output.WARM_RETRY_S", 0):
            async with asyncio.timeout(2), asyncio.TaskGroup() as group:
                group.create_task(self.cache.warm(self.tts, timeout=1))
                await self.started.wait()
                self.release.set()
                self.assertEqual(await self.get(), b"12")
        self.assertEqual(self.tts.ready.await_count, 2)
        self.tts.synthesize.assert_awaited_once_with(self.phrase)
        self.assertEqual(await self.get(), b"12")
        self.assertEqual(self.events, ["cache_miss", "cache_hit"])
        self.assertEqual(self.cache.stats(), {"bytes": 2, "entries": 1, "hits": 1, "misses": 1})

    async def test_warm_timeout_and_busy_allow_dialog_retry(self) -> None:
        self.tts.ready = AsyncMock(side_effect=[False, True])
        self.tts.synthesize = AsyncMock(side_effect=[RuntimeError("busy"), b"12"])
        with self.assertLogs("server", "WARNING") as logs:
            with patch("server.services.speech_output.WARM_READY_TIMEOUT_S", 0):
                await self.cache.warm(self.tts, timeout=1)
            self.tts.synthesize.assert_not_awaited()
            await self.cache.warm(self.tts, timeout=1)
        self.assertIn("TimeoutError", logs.output[0])
        self.assertIn("RuntimeError", logs.output[1])
        self.assertEqual(self.cache.misses, 0)
        self.assertEqual(await self.get(), b"12")
        self.assertEqual(self.cache.size, 2)

    async def test_cancel_first_waiter_keeps_second_alive(self) -> None:
        joined = asyncio.Event()
        async with asyncio.timeout(2), asyncio.TaskGroup() as group:
            first = group.create_task(self.get())
            await self.started.wait()
            second = group.create_task(self.cache.get(self.tts, self.phrase, lambda _: joined.set()))
            await joined.wait()
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            self.release.set()
        self.assertEqual(second.result(), b"12")
        self.tts.synthesize.assert_awaited_once_with(self.phrase)
        self.assertEqual(self.cache.size, 2)

    async def test_clear_during_synthesis_drops_late_write(self) -> None:
        async with asyncio.timeout(2), asyncio.TaskGroup() as group:
            request = group.create_task(self.get())
            await self.started.wait()
            self.cache.clear()
            self.release.set()
        self.assertEqual(request.result(), b"12")
        self.assertEqual(self.cache.size, 0)
        self.assertEqual(await self.get(), b"12")
        self.assertEqual(self.tts.synthesize.await_count, 2)

    async def test_invalid_pcm_and_busy_leave_room_for_retry(self) -> None:
        limit = bytes(MAX_PCM)
        self.tts.synthesize = AsyncMock(side_effect=[
            RuntimeError("HTTP 503"), "12", b"1", bytes(MAX_PCM + 2), b"12", limit, b"34"
        ])
        for error in (RuntimeError, ValueError, ValueError, ValueError):
            with self.assertRaises(error):
                await self.get()
        self.tts.sample_rate = 16000
        with self.assertRaises(ValueError):
            await self.get()
        self.tts.sample_rate = 24000
        self.assertEqual(await self.get(), limit)
        self.assertEqual(self.cache.size, 0)
        self.assertEqual(await self.get(), b"34")
        self.assertEqual(self.cache.size, 2)

    async def test_cancel_last_waiter_during_prefetch_stops_provider(self) -> None:
        started, stopped = asyncio.Event(), asyncio.Event()

        async def source():
            yield None, 0, "Первая."
            yield None, 1, self.phrase
            yield None, 2, "Третья."

        async def synthesize(text):
            if text == self.phrase:
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    stopped.set()
            return b"12"

        self.tts.synthesize = AsyncMock(side_effect=synthesize)
        sentences = source()
        self.addAsyncCleanup(sentences.aclose)
        output = prepared(sentences, lambda text: self.cache.get(self.tts, text, self.events.append), True)
        self.addAsyncCleanup(output.aclose)
        async with asyncio.timeout(2):
            await anext(output)
            await started.wait()
            await output.aclose()
        self.assertTrue(stopped.is_set())
        self.assertEqual(self.cache.size, 0)
        self.assertEqual(self.tts.synthesize.await_args_list, [call("Первая."), call(self.phrase)])

    async def test_cancel_while_reading_discards_late_sentence(self) -> None:
        reading = asyncio.Event()

        async def source():
            yield None, 0, "Первая."
            reading.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                yield None, 1, "Поздняя."

        sentences = source()
        self.addAsyncCleanup(sentences.aclose)
        synthesize = AsyncMock(return_value=b"12")
        output = prepared(sentences, synthesize, True)
        self.addAsyncCleanup(output.aclose)
        async with asyncio.timeout(2):
            await anext(output)
            await reading.wait()
            await output.aclose()
        synthesize.assert_awaited_once_with("Первая.")

    async def test_lifespan_cancels_warmup_after_exception(self) -> None:
        started, stopped = asyncio.Event(), asyncio.Event()

        async def synthesize(text):
            if text == CACHEABLE[0]:
                return b"12"
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        self.tts.synthesize = AsyncMock(side_effect=synthesize)
        providers = Providers(MockAsr(), MockLlm(), self.tts)
        app = create_app(settings(tts_cache_bytes=8, tts_profile="voice-a"), providers)
        async with asyncio.timeout(2):
            with self.assertRaisesRegex(RuntimeError, "shutdown"):
                async with app.router.lifespan_context(app):
                    await started.wait()
                    self.assertEqual(providers.speech_cache.size, 2)
                    raise RuntimeError("shutdown")
        self.assertTrue(stopped.is_set())
        self.assertEqual(providers.speech_cache.size, 0)
