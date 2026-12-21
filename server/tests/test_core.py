"""Автомат состояний и DialogController без сети: цикл, отмена, сбои провайдеров, лимиты."""

from __future__ import annotations

import asyncio
import json
import unittest

from server.core.dialog_controller import EMPTY_REPLY, DialogController, SessionClose
from server.core.state_machine import (InvalidServerTransition, ServerEvent as E,
                                       ServerState as S, next_state)
from server.providers.mock import MockAsr, MockLlm, MockTts
from server.protocol.xiaozhi_v1 import CLOSE_BAD_DATA, CLOSE_POLICY
from server.services.providers import Providers, Reply
from server.tests.helpers import (SID, FakeTransport, client_hello, listen, settings,
                                  speech_packets)


class StateMachineTest(unittest.TestCase):
    def test_full_cycle(self) -> None:
        s = S.IDLE
        for ev, want in ((E.LISTEN_START, S.LISTENING), (E.LISTEN_STOP, S.TRANSCRIBING),
                         (E.TRANSCRIBED, S.THINKING), (E.TOOL_CALL, S.EXECUTING_TOOL),
                         (E.TOOL_DONE, S.THINKING), (E.ANSWERED, S.SYNTHESIZING),
                         (E.TTS_START, S.SPEAKING), (E.TTS_START, S.SPEAKING),
                         (E.TTS_DONE, S.IDLE)):
            s = next_state(s, ev)
            self.assertIs(s, want)

    def test_abort_fail_disconnect(self) -> None:
        for busy in (S.LISTENING, S.TRANSCRIBING, S.THINKING, S.SPEAKING):
            self.assertIs(next_state(busy, E.ABORT), S.IDLE)
        self.assertIs(next_state(S.IDLE, E.ABORT), S.IDLE)
        self.assertIs(next_state(S.THINKING, E.FAIL), S.ERROR)
        self.assertIs(next_state(S.ERROR, E.RECOVER), S.IDLE)
        self.assertIs(next_state(S.SPEAKING, E.DISCONNECT), S.DISCONNECTED)
        self.assertIs(next_state(S.DISCONNECTED, E.LISTEN_START), S.DISCONNECTED)

    def test_invalid(self) -> None:
        with self.assertRaises(InvalidServerTransition):
            next_state(S.SPEAKING, E.LISTEN_START)
        with self.assertRaises(InvalidServerTransition):
            next_state(S.IDLE, E.TRANSCRIBED)


class ControllerTest(unittest.IsolatedAsyncioTestCase):
    def make(self, providers: Providers | None = None, *, animation: bool | None = None,
             interruption: bool = False,
             **kw) -> tuple[DialogController, FakeTransport]:
        t = FakeTransport()
        p = providers or Providers(MockAsr(), MockLlm(), MockTts())
        hello = client_hello()
        if interruption:
            hello.features["interruption"] = True
        if animation is not None:
            hello.features["animation"] = animation
        c = DialogController(SID, hello, p, settings(**kw), t.send_text, t.send_bytes)
        self.addAsyncCleanup(c.close)
        return c, t

    async def speak(self, c: DialogController, frames: int = 10) -> None:
        await c.handle_text(listen("start", mode="manual"))
        self.assertIs(c.state, S.LISTENING)
        for p in speech_packets(frames):
            c.handle_audio(p)
        await c.handle_text(listen("stop"))

    async def test_full_cycle_order(self) -> None:
        c, t = self.make()
        await self.speak(c)
        await c.wait_idle()
        self.assertEqual(t.order, ["stt", "llm", "tts:start", "tts:sentence_start", "audio",
                                   "tts:sentence_start", "audio", "tts:stop"])
        self.assertEqual(len(t.audio), 60)   # 2 предложения по 1,8 с, кадр 60 мс
        self.assertEqual(t.texts[0]["text"], "Вася, какая сегодня погода?")
        self.assertEqual(t.texts[1], {"session_id": SID, "type": "llm", "emotion": "happy"})
        self.assertIs(c.state, S.IDLE)
        self.assertEqual(c.stats["audio_in"], 10)
        self.assertFalse(any("direction" in msg for msg in t.texts))

    async def test_sentence_directions_negotiated_and_validated(self) -> None:
        hint = {"gesture": "chin", "emotion": "thinking", "intensity": 0.7}
        reply = Reply("smug", [" ", "Сейчас.", "Готово.", "Ещё?"],
                      directions=[None, hint, dict(hint, gesture={"command": "reboot"})])
        for enabled in (True, False):
            with self.subTest(animation=enabled):
                p = Providers(MockAsr(), MockLlm(reply), MockTts(seconds=0.06))
                c, t = self.make(p, animation=enabled)
                await self.speak(c)
                await c.wait_idle()
                sentences = [m for m in t.texts if m.get("state") == "sentence_start"]
                self.assertEqual([m["text"] for m in sentences], reply.sentences[1:])
                self.assertEqual(len(t.audio), 3)
                self.assertEqual(t.order[-1], "tts:stop")
                self.assertNotIn("interrupted", t.texts[-1])
                if enabled:
                    self.assertEqual([m["direction"] for m in sentences], [
                        dict(hint, id=1),
                        {"id": 2, "emotion": "neutral", "gesture": "none", "intensity": 0},
                        {"id": 3, "emotion": "smug", "gesture": "listen", "intensity": 0.55}])
                else:
                    self.assertFalse(any("direction" in m for m in t.texts))

    async def test_abort_drops_pending_direction_and_keeps_numbering(self) -> None:
        pending = asyncio.Event()

        class PausedTts(MockTts):
            async def synthesize(self, text: str) -> bytes:
                if text == "Вторая.":
                    pending.set()
                    try:
                        await asyncio.Event().wait()
                    except asyncio.CancelledError:
                        pass  # провайдер успел завершить синтез и вернул устаревший результат
                return await super().synthesize(text)

        llm = MockLlm(Reply("thinking", ["Первая.", "Вторая."]))
        c, t = self.make(Providers(MockAsr(), llm, PausedTts(seconds=0.06)), animation=True)
        await self.speak(c)
        await asyncio.wait_for(pending.wait(), timeout=2)
        await c.handle_text(json.dumps({"session_id": SID, "type": "abort"}))
        self.assertEqual(t.order[-1], "tts:stop")
        self.assertIs(t.texts[-1]["interrupted"], True)
        llm.reply = Reply("happy", ["Другая."])
        await self.speak(c)
        await c.wait_idle()
        self.assertEqual([(m["text"], m["direction"]["id"]) for m in t.texts
                          if m.get("state") == "sentence_start"], [("Первая.", 1), ("Другая.", 2)])
        self.assertEqual(len(t.audio), 2)

    async def test_audio_outside_listening_dropped(self) -> None:
        c, t = self.make()
        for p in speech_packets(3):
            c.handle_audio(p)
        self.assertEqual((c.stats["audio_dropped"], c.stats["audio_in"]), (3, 0))

    async def test_empty_transcript_reply(self) -> None:
        c, t = self.make(Providers(MockAsr(text=""), MockLlm(), MockTts(seconds=0.12)))
        await self.speak(c)
        await c.wait_idle()
        self.assertNotIn("stt", t.order)
        self.assertEqual(t.texts[0]["emotion"], EMPTY_REPLY.emotion)
        self.assertEqual(t.order[-1], "tts:stop")

    async def test_provider_failure_alert_and_recover(self) -> None:
        for prov in (Providers(MockAsr(fail=True), MockLlm(), MockTts()),
                     Providers(MockAsr(), MockLlm(fail=True), MockTts()),
                     Providers(MockAsr(), MockLlm(), MockTts(fail=True))):
            c, t = self.make(prov)
            await self.speak(c)
            await c.wait_idle()
            self.assertIn("alert", t.order)
            alert = next(m for m in t.texts if m["type"] == "alert")
            self.assertEqual(set(alert), {"session_id", "type", "status", "message", "emotion"})
            self.assertEqual(t.order[-2:], ["tts:start", "tts:stop"])  # клиент выходит из THINKING
            self.assertIs(c.state, S.IDLE)
            await self.speak(c)                                         # сессия жива
            self.assertIs(c.state, S.TRANSCRIBING)
            await c.wait_idle()

    async def test_provider_timeout(self) -> None:
        c, t = self.make(Providers(MockAsr(delay=5), MockLlm(), MockTts()),
                         provider_timeout_s=0.05)
        await self.speak(c)
        await c.wait_idle()
        self.assertIn("alert", t.order)
        self.assertIs(c.state, S.IDLE)

    async def test_abort_cancels_pipeline(self) -> None:
        c, t = self.make(Providers(MockAsr(), MockLlm(), MockTts(delay=0.0)), tts_realtime=True,
                         tts_prebuffer_frames=0)
        await self.speak(c)
        for _ in range(50):
            await asyncio.sleep(0.02)
            if "audio" in t.order:
                break
        self.assertIs(c.state, S.SPEAKING)
        await c.handle_text(json.dumps({"session_id": SID, "type": "abort",
                                        "reason": "user_cancel"}))
        self.assertIs(c.state, S.IDLE)
        self.assertFalse(c.busy)
        sent = len(t.audio)
        await asyncio.sleep(0.2)
        self.assertEqual(len(t.audio), sent)          # после abort аудио не идёт
        self.assertEqual(t.order[-1], "tts:stop")
        self.assertNotIn("interrupted", t.texts[-1])
        self.assertLess(sent, 60)

    async def test_interruption_without_gesture_support(self) -> None:
        c, t = self.make(interruption=True, tts_realtime=True, tts_prebuffer_frames=0)
        await self.speak(c)
        async with asyncio.timeout(2):
            while "audio" not in t.order:
                await asyncio.sleep(0.01)
        await c.abort("barge-in")
        self.assertFalse(any("direction" in msg for msg in t.texts))
        self.assertEqual(t.texts[-1], {"type": "tts", "session_id": SID, "state": "stop",
                                       "interrupted": True})

    async def test_abort_while_listening_clears_buffer(self) -> None:
        c, t = self.make()
        await c.handle_text(listen("start", mode="manual"))
        for p in speech_packets(3):
            c.handle_audio(p)
        await c.handle_text(json.dumps({"session_id": SID, "type": "abort"}))
        self.assertIs(c.state, S.IDLE)
        self.assertEqual(len(c._pcm), 0)
        self.assertEqual(t.texts, [])

    async def test_close_cleans_up(self) -> None:
        c, t = self.make(Providers(MockAsr(delay=5), MockLlm(), MockTts()))
        await self.speak(c)
        self.assertTrue(c.busy)
        await c.close()
        self.assertFalse(c.busy)
        self.assertIs(c.state, S.DISCONNECTED)
        self.assertIsNone(c._decoder)
        self.assertIsNone(c._encoder)
        await c.close()   # повторно — без ошибок
        await c.handle_text(listen("start", mode="manual"))
        self.assertIs(c.state, S.DISCONNECTED)

    async def test_bad_messages_ignored(self) -> None:
        c, t = self.make()
        for raw in ('{"type": "listen", ', '[]', '{"type":"tts","state":"stop","session_id":"x"}',
                    '{"type":"system","command":"reboot"}',
                    listen("start", sid="other-session", mode="manual"),
                    json.dumps({"type": "hello", "version": 1})):
            await c.handle_text(raw)
        self.assertIs(c.state, S.IDLE)
        self.assertEqual(c.stats["bad_messages"], 4)
        self.assertEqual(t.texts, [])

    async def test_invalid_opus_closes_after_limit(self) -> None:
        c, _ = self.make(max_bad_frames=3)
        await c.handle_text(listen("start", mode="manual"))
        c.handle_audio(b"\x03")
        c.handle_audio(b"\x03")
        c.handle_audio(speech_packets(1)[0])   # хороший пакет сбрасывает счётчик подряд
        c.handle_audio(b"\x03")
        c.handle_audio(b"\x03")
        with self.assertRaises(SessionClose) as cm:
            c.handle_audio(b"\x03")
        self.assertEqual(cm.exception.code, CLOSE_BAD_DATA)

    async def test_oversized_packet_and_rate_limit(self) -> None:
        c, _ = self.make()
        with self.assertRaises(SessionClose) as cm:
            c.handle_audio(b"\0" * 5000)
        self.assertEqual(cm.exception.code, CLOSE_POLICY)
        now = [0.0]
        c2, _ = self.make(frame_burst=5, max_frames_per_s=10)
        c2._clock = lambda: now[0]
        c2._tokens_at = 0.0
        for _ in range(5):
            c2.handle_audio(b"\xf8\xff\xfe")
        with self.assertRaises(SessionClose) as cm:
            c2.handle_audio(b"\xf8\xff\xfe")
        self.assertEqual(cm.exception.reason, "audio frame rate limit")
        now[0] = 1.0                       # за секунду накопилось 5 токенов (до burst)
        for _ in range(5):
            c2.handle_audio(b"\xf8\xff\xfe")

    async def test_utterance_limit_ends_listening(self) -> None:
        c, t = self.make(max_utterance_s=0.3)       # 5 кадров по 60 мс
        await c.handle_text(listen("start", mode="manual"))
        for p in speech_packets(8):
            c.handle_audio(p)
        self.assertIsNot(c.state, S.LISTENING)
        await c.wait_idle()
        self.assertIn("stt", t.order)
        self.assertEqual(c.stats["audio_in"], 5)
        self.assertEqual(c.stats["audio_dropped"], 3)

    async def test_unknown_emotion_neutral(self) -> None:
        c, t = self.make(Providers(MockAsr(), MockLlm(Reply("ecstatic", ["Да."])),
                                   MockTts(seconds=0.06)))
        await self.speak(c)
        await c.wait_idle()
        self.assertEqual(t.texts[1]["emotion"], "neutral")


if __name__ == "__main__":
    unittest.main()
