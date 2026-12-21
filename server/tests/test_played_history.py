"""История должна переживать обрыв на границе фраз."""
import asyncio
import unittest

from protocol import Custom, encode
from server.core.dialog_controller import DialogController
from server.providers.mock import MockAsr, MockLlm, MockTts
from server.services.providers import Providers, Reply
from server.storage import MemoryStore
from server.tests.helpers import SID, FakeTransport, client_hello, settings


class PlayedHistoryTest(unittest.IsolatedAsyncioTestCase):
    def make(self, tts=None):
        hello = client_hello()
        hello.features["playback"] = True
        transport = FakeTransport()
        providers = Providers(MockAsr(), MockLlm(Reply("happy", ["Один.", "Два.", "Три.", "Четыре.", "Пять."])),
                              tts or MockTts(0.06))
        controller = DialogController(SID, hello, providers, settings(history_enabled=True),
                                      transport.send_text, transport.send_bytes,
                                      store=self.store, device_id="dev")
        self.addAsyncCleanup(controller.close)
        return controller

    def setUp(self):
        self.store = MemoryStore()

    async def ack(self, c, number):
        await c.handle_text(encode(Custom(SID, {"namespace": "playback", "event": "played",
                                               "version": 1, "request_id": "1", "sentence_id": number})))

    async def test_abort_after_stop_only_confirmed_prefix(self):
        c = self.make()
        c._start_turn("Считай")
        await c.wait_idle()
        self.assertFalse(c._turns())
        await self.ack(c, 1)
        await self.ack(c, 1)
        await c.abort("client")
        await self.ack(c, 5)
        await c.close()
        other = self.make()
        await other.restore()
        self.assertEqual([t.assistant for t in other._turns()], ["Один."])
        self.assertEqual(len(self.store.messages), 2)

    async def test_disconnect_during_second(self):
        second = asyncio.Event()

        class Pause(MockTts):
            async def synthesize(self, text):
                if text == "Два.":
                    second.set()
                    await asyncio.Event().wait()
                return await super().synthesize(text)

        c = self.make(Pause(0.06))
        c._start_turn("Считай")
        await asyncio.wait_for(second.wait(), 2)
        await self.ack(c, 1)
        await c.close()
        other = self.make()
        await other.restore()
        self.assertEqual([t.assistant for t in other._turns()], ["Один."])

    async def test_failed_before_audio(self):
        c = self.make(MockTts(fail=True))
        c._start_turn("Считай")
        await c.wait_idle()
        await c.close()
        self.assertEqual([m.role for _, m in self.store.messages], ["user"])
        self.assertFalse(c._turns())

    async def test_final_ack_idempotent(self):
        c = self.make()
        c._start_turn("Считай")
        await c.wait_idle()
        await self.ack(c, 5)
        await self.ack(c, 5)
        self.assertEqual(len(c._turns()), 1)
        await c.close()
        self.assertEqual(len(self.store.messages), 2)
