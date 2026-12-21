"""Проверки очереди, меток, потокового ответа и кэша без сети."""

import asyncio
import json
import unittest
from unittest.mock import AsyncMock

import httpx

from protocol import Custom, encode
from server.core.dialog_controller import CACHEABLE, DialogController
from server.providers.deepseek import DeepSeekLlm, LlmError
from server.providers.mock import MockAsr, MockLlm, MockTts
from server.services.providers import Providers, Reply
from server.services.speech_output import SpeechCache
from server.tests.helpers import (
    SID,
    FakeTransport,
    client_hello,
    listen,
    settings,
    speech_packets,
)
from server.tools.builtin import register_builtin
from server.tools.registry import ToolRegistry


def event(fragment: str = "", **kwargs) -> bytes:
    data = {"choices": [{"delta": {"content": fragment}, **kwargs}]}
    return ("data: " + json.dumps(data) + "\n\n").encode()


DONE = event(finish_reason="stop") + b"data: [DONE]\n\n"


class PipelineTest(unittest.IsolatedAsyncioTestCase):
    def make(self, llm=None, tts=None, *, tools=None, playback=False, **kw) -> DialogController:
        self.t = FakeTransport()
        hello = client_hello()
        hello.features["playback"] = playback
        p = Providers(MockAsr("Тестовая реплика"), llm or MockLlm(), tts or MockTts(0.06))
        c = DialogController(
            SID, hello, p, settings(timing=True, **kw), self.t.send_text, self.t.send_bytes, tools=tools
        )
        self.addAsyncCleanup(c.close)
        return c

    async def start(self, c: DialogController) -> None:
        await c.handle_text(listen("start", mode="manual"))
        c.handle_audio(speech_packets(1)[0])
        await c.handle_text(listen("stop"))

    async def test_presynthesis_overlap_and_abort(self) -> None:
        waiting, cancelled, first = asyncio.Event(), asyncio.Event(), asyncio.Event()
        calls = []

        class Tts(MockTts):
            async def synthesize(self, text):
                calls.append(text)
                if text == "Два.":
                    waiting.set()
                    try:
                        await asyncio.Event().wait()
                    finally:
                        cancelled.set()
                return await super().synthesize(text)

        c = self.make(MockLlm(Reply("happy", ["Один.", "Два.", "Три."])), Tts(0.06), tts_prefetch=True)

        async def hold_frame(packet):
            first.set()
            await asyncio.Event().wait()

        c._send_bytes = hold_frame
        await self.start(c)
        async with asyncio.timeout(2):
            await first.wait()
            await waiting.wait()
            await c.abort("test")
        self.assertTrue(cancelled.is_set())
        self.assertEqual(calls, ["Один.", "Два."])
        self.assertIn("interrupted", c.timing.events)
        self.assertEqual(self.t.order[-1], "tts:stop")

    async def test_failed_second_no_repeat(self) -> None:
        tts = MockTts()
        tts.synthesize = AsyncMock(side_effect=[bytes(2880), RuntimeError()])
        c = self.make(tts=tts, tts_prefetch=True)
        await self.start(c)
        await c.wait_idle()
        self.assertEqual(self.t.order.count("tts:sentence_start"), 1)
        self.assertEqual(len(self.t.audio), 1)
        self.assertEqual(self.t.order[-2:], ["alert", "tts:stop"])
        self.assertIn("failed", c.timing.events)

    async def test_playback_boundaries_and_privacy(self) -> None:
        c = self.make(playback=True, tts_prefetch=True)
        await self.start(c)
        await c.wait_idle()
        markers = [m["payload"] for m in self.t.texts if m["type"] == "custom"]
        self.assertEqual([m["event"] for m in markers], ["start", "sentence_end", "sentence_end"])
        ack = dict(markers[-1], event="played")
        for payload in [
            dict(ack, request_id="3"),
            dict(ack, sentence_id=True),
            dict(ack, sentence_id=3),
            ack,
            ack,
        ]:
            await c.handle_text(encode(Custom(SID, payload)))
        self.assertEqual(len(c.timing.events["played_ack"]), 1)
        self.assertLessEqual(c.timing.events["asr_end"][0], c.timing.events["first_audio"][0])
        self.assertNotIn("Вася", json.dumps(c.timing.events, ensure_ascii=False))
        await c.close()
        self.assertFalse(c.timing.events)

    async def test_cache_whitelist_budget_profile_and_empty(self) -> None:
        tts = MockTts(0.06)
        tts.synthesize = AsyncMock(side_effect=[b"", b"12", b"34", b"56", b"78", b"90"])
        cache = SpeechCache(2, "model-a", CACHEABLE)

        async def get(text):
            return await cache.get(tts, text, lambda _: None)

        self.assertFalse(await get("Ну?"))
        self.assertEqual(await get("Ну?"), b"12")
        self.assertEqual(await get("Ну?"), b"12")
        cache.profile = "model-b"
        self.assertEqual(await get("Ну?"), b"34")
        self.assertEqual(await get("Данные пользователя"), b"56")
        self.assertEqual(await get("Данные пользователя"), b"78")
        self.assertEqual(await get("Слушаю."), b"90")
        self.assertEqual(cache.stats(), {"bytes": 2, "entries": 1, "hits": 1, "misses": 4})
        cache.clear()
        self.assertEqual(cache.size, 0)

    def deepseek(self, **kw) -> DeepSeekLlm:
        def handler(request):
            self.assertTrue(json.loads(request.content)["stream"])
            return httpx.Response(200, **kw)

        provider = DeepSeekLlm("test", "test", system_prompt="json", transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(provider.close)
        return provider

    async def test_stream_before_done(self) -> None:
        transport = self.t = FakeTransport()

        class Stream(httpx.AsyncByteStream):
            async def __aiter__(self):
                for piece in (
                    '{"emotion":"happy","directions":[],"sentences":["г. Мос',
                    "ква, 3,",
                    "14. {+У",
                    'ра!}",',
                ):
                    yield event(piece)
                async with asyncio.timeout(1):
                    while not transport.audio:
                        await asyncio.sleep(0.002)
                yield event('"Дальше."]}') + DONE

        c = self.make(self.deepseek(stream=Stream()), llm_stream=True, tts_prefetch=True)
        c._send_bytes = transport.send_bytes
        await self.start(c)
        await c.wait_idle()
        self.assertEqual(
            [m["text"] for m in self.t.texts if m.get("state") == "sentence_start"],
            ["г. Москва, 3,14. Ура!", "Дальше."],
        )
        self.assertLess(c.timing.events["first_audio"][0], c.timing.events["llm_end"][0])
        self.assertEqual(len(transport.audio), 2)

    async def test_stream_abort_closes_http(self) -> None:
        waiting, closed = asyncio.Event(), asyncio.Event()

        class Slow(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield event('{"emotion":"happy","directions":[],"sentences":["Раз.",')
                waiting.set()
                await asyncio.Event().wait()

            async def aclose(self):
                closed.set()

        c = self.make(self.deepseek(stream=Slow()), llm_stream=True, tts_prefetch=True)
        await self.start(c)
        await asyncio.wait_for(waiting.wait(), 1)
        await c.abort("test")
        self.assertTrue(closed.is_set())
        self.assertEqual(self.t.order[-1], "tts:stop")

    async def test_tool_selection_is_not_streamed(self) -> None:
        tools = ToolRegistry()
        register_builtin(tools)
        llm = MockLlm(rules=[(("тестовая",), "get_time", {})])
        llm.stream_answer = AsyncMock(side_effect=AssertionError())
        c = self.make(llm, tools=tools, llm_stream=True)
        await self.start(c)
        await c.wait_idle()
        self.assertEqual(len(llm.calls), 2)
        llm.stream_answer.assert_not_called()
        self.assertIn("tool_end", c.timing.events)
        self.assertEqual(len(self.t.audio), 1)

    async def test_chat_with_registered_tools_and_action_routing(self) -> None:
        def handler(request):
            body = json.loads(request.content)
            requests.append((body["stream"], bool(body.get("tools"))))
            data = '{"emotion":"happy","directions":[],"sentences":["Ответ."]}'
            if body["stream"]:
                return httpx.Response(200, content=event(data) + DONE)
            return httpx.Response(200, json={"choices": [{"message": {"content": data}}]})

        requests = []
        llm = DeepSeekLlm("test", "test", system_prompt="json", transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(llm.close)
        tools = ToolRegistry()
        register_builtin(tools)
        for phrase, stream in [
            ("Вася, сколько будет два плюс два?", True),
            ("расскажи про солнечную систему в пяти предложениях", True),
            ("Расскажи сказку", True),
            ("расскажи про погоду", False),
            ("Расскажи будет ли дождь", False),
            ("расскажи про космос и запомни это", False),
            ("расскажи про мой сервер", False),
            ("расскажи анекдот и включи свет", False),
            ("Привет, запомни мой адрес", False),
            ("Вася сколько времени", False),
        ]:
            with self.subTest(phrase=phrase):
                c = self.make(llm, tools=tools, llm_stream=True)
                c._start_turn(phrase)
                await c.wait_idle()
                self.assertEqual(requests.pop(), (stream, not stream))
                self.assertEqual(len(self.t.audio), 1)

    async def test_stream_timeout_leaves_budget_for_full_reply(self) -> None:
        closed = asyncio.Event()

        class Slow(httpx.AsyncByteStream):
            async def __aiter__(self):
                await asyncio.Event().wait()
                yield DONE

            async def aclose(self):
                closed.set()

        def handler(request):
            if json.loads(request.content)["stream"]:
                return httpx.Response(200, stream=Slow())
            self.assertTrue(closed.is_set())
            return httpx.Response(200, json={"choices": [{"message": {"content": "Ответ."}}]})

        llm = DeepSeekLlm("test", "test", system_prompt="json", transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(llm.close)
        c = self.make(llm, llm_stream=True, provider_timeout_s=0.4)
        await self.start(c)
        await c.wait_idle()
        self.assertEqual(len(self.t.audio), 1)
        self.assertIn("sent", c.timing.events)

    async def test_fallback_only_before_first_sentence(self) -> None:
        for first, full, expected in [
            (b"data: invalid\n", "Повтор.", ["Повтор."]),
            (b'data: {"choices":[123]}\n', "Повтор.", ["Повтор."]),
            (httpx.ReadTimeout("test"), "Повтор.", ["Повтор."]),
            (b"data: []\n", "<tool_call>", []),
            (event('{"emotion":"happy","directions":[],"sentences":["Раз.",'), "Повтор.", ["Раз."]),
        ]:
            requests = []

            def handler(request):
                streaming = json.loads(request.content)["stream"]
                requests.append(streaming)
                if streaming:
                    if isinstance(first, Exception):
                        raise first
                    return httpx.Response(200, content=first)
                content = json.dumps({"sentences": [full]})
                return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

            with self.subTest(first=first):
                llm = DeepSeekLlm("test", "test", system_prompt="json", transport=httpx.MockTransport(handler))
                self.addAsyncCleanup(llm.close)
                c = self.make(llm, llm_stream=True, tts_prefetch=True)
                await self.start(c)
                await c.wait_idle()
                self.assertEqual(requests, [True] if expected == ["Раз."] else [True, False])
                self.assertEqual([m["text"] for m in self.t.texts if m.get("state") == "sentence_start"],
                                 expected)

    async def test_malformed_stream_no_service_data(self) -> None:
        for raw in [
            event('{"emotion":"happy","directions":[],"sentences":["Фра'),
            event('{"emotion":"happy","directions":[],"sentences":["{+Ой"]}') + DONE,
            event('{"sentences":["<｜DSML｜ calls>"]}') + DONE,
            b'data: {"choices":[{"delta":{"tool_calls":[{"function":{"arguments":"{"}}]}}]}\n\n' + DONE,
        ]:
            with self.subTest(raw=raw):
                llm = self.deepseek(content=raw)
                with self.assertRaises(LlmError):
                    async for reply in llm.stream_answer("тест"):
                        self.fail(str(reply))

    async def test_stream_line_limit_before_newline(self) -> None:
        class Endless(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"data: " + b"x" * 32768
                yield b"x" * 32768
                raise AssertionError("Чтение превышает лимит строки")

        llm = self.deepseek(stream=Endless())
        with self.assertRaisesRegex(LlmError, "Слишком большое событие"):
            await anext(llm.stream_answer("тест"))

    async def test_slow_barge_in_cannot_abort_new_request(self) -> None:
        entered, cancelling, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        class Slow(MockTts):
            async def synthesize(self, text):
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelling.set()
                    await release.wait()

        c = self.make(tts=Slow(0.06))
        await self.start(c)
        async with asyncio.timeout(2):
            await entered.wait()
            first = asyncio.create_task(c.abort("barge-in"))
            await cancelling.wait()
            await c.abort("button")
            c.providers.tts = MockTts(0.06)
            await self.start(c)
            release.set()
            await first
            await c.wait_idle()
        self.assertEqual(self.t.order.count("tts:stop"), 1)
        self.assertEqual(len(self.t.audio), 2)
        self.assertNotIn("alert", self.t.order)

    async def test_directions_in_both_json_orders(self) -> None:
        hint = {"emotion": "curious", "gesture": "listen", "intensity": 0.7}
        for data in (
            {"emotion": "happy", "sentences": ["Привет!"], "directions": [hint]},
            {"emotion": "happy", "directions": [hint], "sentences": ["Привет!"]},
        ):
            content = json.dumps(data, ensure_ascii=False)
            llm = self.deepseek(content=b"".join(event(c) for c in content) + DONE)
            replies = [reply async for reply in llm.stream_answer("тест")]
            self.assertEqual(replies, [Reply("happy", ["Привет!"], directions=[hint])])

    async def test_live_timeout_leaves_time_for_recording(self) -> None:
        from unittest.mock import patch

        from server.providers.tinyasr import TinyAsr
        from server.services.asr_stream import SpeechInput

        provider = TinyAsr("ws://test", timeout_s=0.1, mode="live")
        provider.transcribe = AsyncMock(return_value="заново")
        c = self.make(provider_timeout_s=0.1)
        c._input = SpeechInput(provider)
        ws = AsyncMock()

        async def receive():
            if ws.recv.await_count == 1:
                return '{"type":"ready"}'
            await asyncio.Event().wait()

        ws.recv.side_effect = receive
        with patch("server.providers.tinyasr.connect") as conn:
            conn.return_value.__aenter__.return_value = ws
            await self.start(c)
            await c.wait_idle()
        provider.transcribe.assert_awaited_once()
        self.assertEqual(self.t.texts[0]["text"], "заново")
        self.assertEqual(self.t.order.count("stt"), 1)
