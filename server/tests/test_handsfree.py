"""server/04: режим «без кнопки» — VAD-фразы, обращение «Вася», окно диалога, перебивание.

VAD — заглушка со сценарием (настоящий Silero VAD — только если задан VASYA_TEST_VAD_MODEL и стоит
sherpa-onnx). Запуск из ~/robot: python -m unittest server.tests.test_handsfree
"""

from __future__ import annotations

import asyncio
import os
import time
import unittest
from unittest.mock import AsyncMock, Mock

from server.core.dialog_controller import DialogController
from server.core.state_machine import ServerEvent, ServerState as S
from server.providers.mock import MockAsr, MockLlm, MockTts
from server.services.providers import Providers
from server.services.speaker import VoiceLock
from server.services.vad import find_wake_word, only_wake_word

from .helpers import SID, FakeTransport, client_hello, listen, settings, speech_packets

PACKET = speech_packets(1)[0]


class FakeVad:
    """Сценарий: что вернёт очередной accept() — ("speech"|"quiet", [фразы])."""

    def __init__(self) -> None:
        self.speech = False
        self.next_segments: list[bytes] = []
        self.resets = 0

    def accept(self, pcm: bytes) -> list[bytes]:
        out, self.next_segments = self.next_segments, []
        return out

    def reset(self) -> None:
        self.resets += 1
        self.speech = False


class FakeSpeaker:
    """Голос = первый байт PCM: голос 1 -> [1,0], голос 2 -> [0,1], голос 3 -> почти как 1."""

    VECS = {1: [1.0, 0.0], 2: [0.0, 1.0], 3: [0.8, 0.6]}

    def embed(self, pcm: bytes):
        secs = len(pcm) / 32000
        return None if secs < 0.5 else (self.VECS[pcm[0]], secs)


def seg(voice: int, secs: float = 2.0) -> bytes:
    return bytes([voice, 0]) * int(16000 * secs)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class HandsFreeTest(unittest.IsolatedAsyncioTestCase):
    async def test_only_original_speaker_can_continue_visual_topic(self):
        c = self.make(["Вася, опиши мою внешность", "А сейчас?", "А теперь?", "Вася, а сейчас?"],
                      speaker=FakeSpeaker())
        c.vision = Mock(ask=AsyncMock(return_value="Вижу очки."), described=True)
        await self.on(c)
        await self.say(c, voice=seg(1))
        self.assertIn("lookback_ms", c.vision.ask.await_args.kwargs)
        await self.say(c, voice=seg(1, 0.3))
        self.assertEqual(c.vision.ask.await_count, 1)
        await self.say(c, voice=seg(1, 0.75))
        self.assertEqual(c.vision.ask.await_count, 2)
        self.assertIn("внешность", c.vision.ask.await_args.args[1])
        await self.say(c, voice=seg(2))
        self.assertEqual(c.vision.ask.await_count, 2)
        self.assertFalse(c._visual_topic)

    async def test_rejected_overlap_does_not_block_next_fresh_wake(self):
        c = self.make(["Вася привет", "Вася который час"], speaker=FakeSpeaker())
        await self.on(c)
        await self.say(c, voice=seg(1))
        c.state = S.SPEAKING
        self.vad.speech = True
        c.handle_audio(PACKET)
        c._go(ServerEvent.TTS_DONE)
        c._open_attention()
        await self.say(c, voice=seg(2))
        self.assertEqual(self.stt(), ["Вася привет"])
        await self.say(c, voice=seg(2))
        self.assertEqual(self.stt()[-1], "Вася который час")
        self.assertEqual(c.stats["interrupt_recheck_rejected"], 1)

    async def test_padding_does_not_turn_short_followup_into_long_speech(self):
        from server.services.vad import VadSegment
        speaker = FakeSpeaker()
        speaker.VECS = {**speaker.VECS, 0: [0.55, 0.835]}
        c = self.make(["Вася привет", "Какой цвет"], speaker=speaker)
        await self.on(c)
        await self.say(c, voice=seg(1))
        sample = VadSegment(bytes(16000) + seg(1, 1.1), 16000)
        self.assertFalse(await c._caller_matches(sample))
        await self.say(c, voice=sample)
        self.assertEqual(self.stt()[-1], "Какой цвет")

    async def test_face_confirmation_checks_original_voice_even_after_wake(self):
        c = self.make(["Вася запомни моё лицо меня зовут Ира", "Вася да", "да",
                       "Вася подтверждаю"], speaker=FakeSpeaker())
        c.vision = Mock(ask=AsyncMock(return_value="Запомнил."))
        await self.on(c)
        await self.say(c, voice=seg(1))
        self.assertIsNotNone(c._pending)
        await self.say(c, voice=seg(2))
        await self.say(c, voice=seg(1, 0.3))
        c.vision.ask.assert_not_awaited()
        await self.say(c, voice=seg(1))
        c.vision.ask.assert_awaited_once_with("enroll", "Ира")

    def make(self, texts: list[str], *, llm: MockLlm | None = None, tts: MockTts | None = None,
             real_clock: bool = False, speaker: FakeSpeaker | None = None, **kw):
        self.t, self.vad = FakeTransport(), FakeVad()
        self.clock = time.monotonic if real_clock else Clock()   # реальный темп TTS — только с настоящими часами
        self.asr = MockAsr(texts)
        self.llm = llm or MockLlm()
        p = Providers(self.asr, self.llm, tts or MockTts(seconds=0.12))
        kw.setdefault("max_frames_per_s", 1000)
        kw.setdefault("frame_burst", 1000)
        c = DialogController(SID, client_hello(), p, settings(**kw), self.t.send_text, self.t.send_bytes,
                             self.clock, vad_factory=lambda: self.vad, speaker=speaker)
        self.addAsyncCleanup(c.close)
        return c

    async def on(self, c: DialogController) -> None:
        await c.handle_text(listen("start", mode="realtime"))
        self.assertIs(c.state, S.IDLE)
        self.assertIsNotNone(c._vad)

    async def say(self, c: DialogController, *, frames: int = 3, voice: bytes = b"\1\0" * 1600) -> None:
        """Фраза: несколько кадров речи, затем тишина и готовый сегмент от VAD."""
        self.vad.speech = True
        for _ in range(frames):
            c.handle_audio(PACKET)
            self.clock.now += 0.06
        self.vad.speech = False
        self.vad.next_segments = [voice]
        c.handle_audio(PACKET)
        await self.settle(c)

    async def settle(self, c: DialogController) -> None:
        for _ in range(1200):                      # до 6 с: ответы в реальном темпе
            await asyncio.sleep(0)
            if c._hear_task is None and not c.busy and not c._side_tasks:
                return
            await asyncio.sleep(0.005)
        self.fail("конвейер не завершился")

    def faces(self) -> list[str]:
        return [d["payload"]["state"] for d in self.t.texts
                if d["type"] == "custom" and d["payload"]["event"] == "attention"]

    def speech_states(self) -> list[str]:
        return [d["payload"]["state"] for d in self.t.texts
                if d["type"] == "custom" and d["payload"]["event"] == "speech_status"]

    def stt(self) -> list[str]:
        return [d["text"] for d in self.t.texts if d["type"] == "stt"]

    async def test_ignored_without_wake_word(self) -> None:
        c = self.make(["какая сегодня погода", "включи телевизор погромче"])
        await self.on(c)
        await self.say(c)
        await self.say(c)
        self.assertEqual((self.stt(), self.llm.calls, self.t.audio), ([], [], []))   # чужая речь — тишина
        self.assertEqual((c.stats["heard"], c.stats["ignored"]), (2, 2))
        self.assertEqual(len(c._history), 0)
        self.assertEqual([d["payload"] for d in self.t.texts], [
            {"namespace": "jarvis", "event": "speech_status", "state": state}
            for state in ["hearing", "recognizing", "no_wake"] * 2
        ])

    async def test_previous_rejection_does_not_cover_next_recognition(self) -> None:
        c = self.make(["фон", "Вася"])
        await self.on(c)
        self.vad.next_segments = [b"\1\0" * 1600, b"\2\0" * 1600]
        c.handle_audio(PACKET)
        await self.settle(c)
        self.assertEqual(c.stats["ignored"], 1)
        self.assertEqual(self.speech_states(), ["recognizing", "recognizing"])
        self.assertEqual(self.stt(), ["Вася"])

    async def test_speech_status_wake_gate_and_asr_failures(self) -> None:
        c = self.make([])
        await self.on(c)
        c._wake_monitor = Mock()
        c._wake_monitor.allow.return_value = False
        self.asr.transcribe = AsyncMock(side_effect=["  ", RuntimeError("private")])
        await self.say(c)
        self.asr.transcribe.assert_not_awaited()
        c._wake_monitor = None
        await self.say(c)
        with self.assertLogs("server.core.handsfree", level="ERROR"):
            await self.say(c)
        self.assertEqual(self.speech_states(), [
            "hearing", "recognizing", "no_wake",
            "hearing", "recognizing", "unclear",
            "hearing", "recognizing", "asr_error",
        ])
        self.assertEqual(self.stt(), [])

    async def test_wake_word_then_followup_window(self) -> None:
        c = self.make(["вася какая погода завтра", "а послезавтра", "просто разговор в комнате"],
                      followup_s=10)
        await self.on(c)
        await self.say(c)
        self.assertEqual(self.stt(), ["вася какая погода завтра"])
        self.assertEqual(self.t.order[:5], ["custom", "custom", "custom", "stt", "llm"])
        self.assertEqual([d["payload"]["state"] for d in self.t.texts[:3]],
                         ["hearing", "recognizing", "thinking"])
        self.assertEqual(self.faces(), ["thinking", "listening"])                 # после ответа — слушаю
        self.clock.now += 5                                                        # в окне диалога
        await self.say(c)
        self.assertEqual(self.stt()[-1], "а послезавтра")
        self.assertEqual(self.speech_states(), ["hearing", "recognizing"] * 2)
        self.assertEqual(len(self.llm.calls), 2)
        self.clock.now += 11                                                       # окно закрылось
        await self.say(c)
        self.assertEqual((len(self.llm.calls), c.stats["ignored"]), (2, 1))

    async def test_phrase_started_inside_window_is_accepted(self) -> None:
        c = self.make(["вася привет", "длинное продолжение без имени"], followup_s=10)
        await self.on(c)
        await self.say(c)
        self.clock.now += 9.9
        self.vad.speech = True
        c.handle_audio(PACKET)                       # начал говорить за 0,1 с до конца окна
        self.clock.now += 4
        await self.say(c)
        self.assertEqual(self.stt()[-1], "длинное продолжение без имени")

    async def test_wake_word_alone_gets_canned_ack(self) -> None:
        c = self.make(["вася", "который час"])
        await self.on(c)
        await self.say(c)
        self.assertEqual(self.llm.calls, [])                       # «Ну?» — без LLM и без истории
        self.assertEqual(len(c._history), 0)
        self.assertTrue(self.t.audio)
        await self.say(c)                                          # дальше — без имени
        self.assertEqual([call["text"] for call in self.llm.calls], ["который час"])

    async def test_barge_in_stops_answer_and_listens(self) -> None:
        c = self.make(["вася расскажи длинную историю", "стоп хватит"], tts=MockTts(seconds=1.2),
                      tts_realtime=True, barge_in_ms=180, real_clock=True)
        await self.on(c)
        self.vad.speech = True
        c.handle_audio(PACKET)
        self.vad.speech = False
        self.vad.next_segments = [b"\1\0" * 1600]
        c.handle_audio(PACKET)
        for _ in range(400):                                       # ждём, пока Вася заговорит
            await asyncio.sleep(0.005)
            if c.state is S.SPEAKING and self.t.audio:
                break
        self.assertIs(c.state, S.SPEAKING)
        sent = len(self.t.audio)
        self.vad.speech = True
        for _ in range(2):
            c.handle_audio(PACKET)                                 # 120 мс речи — ещё не перебивание
        self.assertEqual(c.stats["barge_in"], 0)
        c.handle_audio(PACKET)                                     # 180 мс — перебил
        await asyncio.sleep(0.05)
        self.assertEqual((c.stats["barge_in"], c.state), (1, S.IDLE))
        self.assertEqual(self.t.order[-2:], ["tts:stop", "custom"])
        self.assertLess(len(self.t.audio), sent + 4)               # звук оборван
        self.vad.speech = False
        self.vad.next_segments = [b"\1\0" * 1600]
        c.handle_audio(PACKET)
        await self.settle(c)
        self.assertEqual(self.stt()[-1], "стоп хватит")            # продолжение принято без «Вася»

    async def test_barge_in_can_be_disabled_and_ignores_thinking(self) -> None:
        c = self.make(["вася привет"], tts=MockTts(seconds=0.6), tts_realtime=True, barge_in=False, real_clock=True)
        await self.on(c)
        self.vad.speech = True
        c.handle_audio(PACKET)
        self.vad.speech = False
        self.vad.next_segments = [b"\1\0" * 1600]
        c.handle_audio(PACKET)
        for _ in range(400):
            await asyncio.sleep(0.005)
            if c.state is S.SPEAKING:
                break
        self.vad.speech = True
        for _ in range(20):
            c.handle_audio(PACKET)
        self.assertEqual((c.stats["barge_in"], c.state), (0, S.SPEAKING))
        self.vad.speech = False
        await self.settle(c)

    async def test_listen_stop_turns_mode_off_and_manual_still_works(self) -> None:
        c = self.make(["вася привет", "ручная фраза"])
        await self.on(c)
        await c.handle_text(listen("stop"))
        self.assertIsNone(c._vad)
        self.vad.next_segments = [b"\1\0" * 1600]
        c.handle_audio(PACKET)                                     # вне режима и вне LISTENING — отброшено
        self.assertEqual(c.stats["audio_dropped"], 1)
        await c.handle_text(listen("start", mode="manual"))
        c.handle_audio(PACKET)
        await c.handle_text(listen("stop"))
        await c.wait_idle()
        self.assertEqual(self.stt(), ["вася привет"])              # первая фраза mock ASR — ручной цикл цел

    async def test_no_vad_configured(self) -> None:
        t = FakeTransport()
        c = DialogController(SID, client_hello(), Providers(MockAsr(), MockLlm(), MockTts()),
                             settings(), t.send_text, t.send_bytes)
        self.addAsyncCleanup(c.close)
        await c.handle_text(listen("start", mode="realtime"))
        self.assertIsNone(c._vad)
        c.handle_audio(PACKET)
        self.assertEqual(c.stats["audio_dropped"], 1)

    async def test_empty_interruption_expires_with_attention(self) -> None:
        c = self.make([" ", "фоновая речь"], followup_s=10)
        await self.on(c)
        c._accept_next = True
        c._open_attention()
        await self.say(c)
        self.clock.now += 11
        c._attention_check()
        await self.say(c)
        self.assertEqual((len(self.llm.calls), c.stats["ignored"]), (0, 1))

    async def test_voice_ignores_pre_roll_but_asr_keeps_it(self) -> None:
        from server.services.vad import VadSegment

        class Speaker:
            def embed(self, pcm):
                return ([1., 0.] if pcm.startswith(bytes(16000)) else [0., 1.], 2.)

        c = self.make(["вася привет"], speaker=Speaker())
        await self.on(c)
        await self.say(c, voice=VadSegment(bytes(16000) + seg(1), 16000))
        c._accept_next = True
        segment = VadSegment(seg(2, 0.5) + seg(1), 16000)
        self.asr.transcribe = AsyncMock(return_value="повтори")
        await self.say(c, voice=segment)
        self.asr.transcribe.assert_awaited_once_with(seg(2, 0.5) + seg(1), 16000)
        self.assertEqual(self.stt()[-1], "повтори")

    async def test_only_caller_can_interrupt(self) -> None:
        speaker = FakeSpeaker()
        speaker.VECS = {**speaker.VECS, 4: [0.5, 0.8660254]}
        c = self.make(["вася привет", "повтори"], speaker=speaker, barge_in_ms=60)
        await self.on(c)
        await self.say(c, voice=seg(1))
        c.state = S.SPEAKING
        c._speaking = True
        for voice in (2, 4, 1):
            self.vad.speech = True
            for _ in range(15):
                c._handsfree_audio(seg(voice, 0.06), self.clock.now)
                self.clock.now += 0.06
            async with asyncio.timeout(2):
                while c._side_tasks:
                    await asyncio.sleep(0.005)
            if voice != 1:
                self.assertIs(c.state, S.SPEAKING)
            else:
                self.assertIs(c.state, S.IDLE)
            self.vad.speech = False
            self.vad.next_segments = [seg(voice)]
            c._handsfree_audio(seg(voice, 0.06), self.clock.now)
            async with asyncio.timeout(2):
                while c._side_tasks:
                    await asyncio.sleep(0.005)
        await self.settle(c)
        self.assertEqual(c.stats["barge_in"], 1)
        self.assertEqual(self.stt()[-1], "повтори")
        self.assertEqual(self.speech_states(), [
            "hearing", "recognizing", "checking", "other_voice",
            "checking", "other_voice", "checking", "recognizing",
        ])

    async def test_segment_during_tts_cancellation(self) -> None:
        c = self.make(["вася привет", "повтори"], speaker=FakeSpeaker())
        await self.on(c)
        await self.say(c, voice=seg(1))
        c.state = S.SPEAKING
        c._speaking = True
        cancelling, release = asyncio.Event(), asyncio.Event()

        async def speech() -> None:
            try:
                await asyncio.Event().wait()
            finally:
                cancelling.set()
                await release.wait()

        c._task = asyncio.create_task(speech())
        self.addCleanup(release.set)
        await asyncio.sleep(0)
        self.vad.speech = True
        for _ in range(10):
            c._handsfree_audio(seg(1, 0.06), self.clock.now)
        await asyncio.wait_for(cancelling.wait(), 2)
        self.vad.speech = False
        self.vad.next_segments = [seg(1)]
        c.handle_audio(PACKET)
        release.set()
        await self.settle(c)
        self.assertEqual(self.stt()[-1], "повтори")

    async def test_short_interruption_preserves_finished_segment(self) -> None:
        c = self.make(["вася привет", "стоп"], speaker=FakeSpeaker(), barge_in_ms=60)
        await self.on(c)
        await self.say(c, voice=seg(1))
        c.state = S.SPEAKING
        c._speaking = True
        await self.say(c, frames=2, voice=seg(1, 0.8))
        self.assertEqual((c.stats["barge_in"], self.stt()[-1]), (1, "стоп"))
        self.assertEqual(self.speech_states()[-2:], ["checking", "recognizing"])

    async def test_wake_during_answer_cannot_replace_caller(self) -> None:
        c = self.make(["вася привет", "повтори"], speaker=FakeSpeaker())
        await self.on(c)
        await self.say(c, voice=seg(1))
        c.state = S.SPEAKING
        self.vad.speech = True
        c.handle_audio(PACKET)
        c._go(ServerEvent.TTS_DONE)
        c._open_attention()
        await self.say(c, voice=seg(2))
        self.assertEqual(c.stats["other_voice"], 1)
        self.assertEqual(self.speech_states()[-1], "other_voice")
        await self.say(c, voice=seg(1))
        self.assertEqual(self.stt()[-1], "повтори")

    async def test_only_the_caller_is_heard(self) -> None:
        c = self.make(["вася какая погода", "включи телевизор", "а завтра", "вася привет"],
                      followup_s=10, speaker=FakeSpeaker())
        await self.on(c)
        await self.say(c, voice=seg(1))                       # позвал голос 1
        self.assertEqual(len(self.llm.calls), 1)
        self.clock.now += 3
        await self.say(c, voice=seg(2))                       # в окне говорит голос 2 — игнор
        self.assertEqual((len(self.llm.calls), c.stats["other_voice"]), (1, 1))
        self.assertEqual(self.speech_states()[-3:], ["hearing", "recognizing", "other_voice"])
        await self.say(c, voice=seg(3))                       # похожий на голос 1 — принят
        self.assertEqual(self.stt()[-1], "а завтра")
        self.assertEqual(len(self.llm.calls), 2)
        await self.say(c, voice=seg(2))                       # «Вася» другим голосом — новый диалог
        self.assertEqual((len(self.llm.calls), c.stats["other_voice"]), (3, 1))

    async def test_short_phrases_and_expiry(self) -> None:
        c = self.make(["вася привет", "да", "а потом"], followup_s=10, speaker=FakeSpeaker())
        await self.on(c)
        await self.say(c, voice=seg(1))
        await self.say(c, voice=seg(2, 0.3))                  # короче 0,5 с и сверить уже есть с чем — не принимаем
        self.assertEqual((len(self.llm.calls), c.stats["other_voice"]), (1, 1))
        self.assertTrue(c._voice.verifiable)
        self.clock.now += 11                                  # окно закрылось
        c._attention_check()
        self.assertFalse(c._voice.verifiable)                 # отпечаток выброшен
        await self.say(c, voice=seg(2))                       # без «Вася» — игнор как раньше
        self.assertEqual((len(self.llm.calls), c.stats["ignored"]), (1, 1))

    async def test_off_without_model(self) -> None:
        c = self.make(["вася привет", "что угодно"], followup_s=10)
        await self.on(c)
        await self.say(c, voice=seg(1))
        await self.say(c, voice=seg(2))
        self.assertEqual((len(self.llm.calls), c.stats["other_voice"]), (2, 0))

    async def test_detect_opens_window(self) -> None:
        c = self.make(["который час"])
        await self.on(c)
        await c.handle_text(listen("detect", text="кнопка"))
        await asyncio.sleep(0.01)
        self.assertEqual(self.faces(), ["listening"])
        await self.say(c)
        self.assertEqual(self.stt(), ["который час"])


class VoiceLockUnitTest(unittest.TestCase):
    def test_lock(self) -> None:
        lock = VoiceLock(0.6)
        self.assertTrue(lock.matches([0.0, 1.0], 2.0))        # хозяина нет — принимаем
        lock.adopt([1.0, 0.0], 0.8)
        self.assertTrue(lock.matches([0.0, 1.0], 2.0))        # речи мало — сверять рано
        lock.refine([1.0, 0.0], 2.0)
        self.assertFalse(lock.matches([0.0, 1.0], 2.0))
        self.assertTrue(lock.matches([0.8, 0.6], 2.0))
        self.assertTrue(lock.matches([0.55, 0.835], 1.0))     # короткая фраза — порог ниже на 0,1
        self.assertFalse(lock.matches([0.55, 0.835], 2.0))
        lock.clear()
        self.assertFalse(lock.verifiable)


class WakeWordTest(unittest.TestCase):
    def test_find(self) -> None:
        for text in ("вася привет", "эй васька который час", "слушай вась сделай потише", "ну василий"):
            self.assertTrue(find_wake_word(text), text)
        for text in ("васильки в поле", "какая погода", "квася свежего", "массив данных", ""):
            self.assertFalse(find_wake_word(text), text)

    def test_only(self) -> None:
        self.assertTrue(only_wake_word("вася"))
        self.assertTrue(only_wake_word("эй вася"))
        self.assertFalse(only_wake_word("вася привет"))
        self.assertFalse(only_wake_word(""))


VAD_MODEL = os.environ.get("VASYA_TEST_VAD_MODEL", "")
WAV = os.environ.get("VASYA_TEST_VAD_WAV", "")


@unittest.skipUnless(VAD_MODEL and WAV, "VASYA_TEST_VAD_MODEL/VASYA_TEST_VAD_WAV не заданы — Silero VAD не проверен")
class RealVadTest(unittest.TestCase):
    def test_segments_speech(self) -> None:
        import wave
        from server.services.vad import build_vad_factory
        vad = build_vad_factory(VAD_MODEL)()
        with wave.open(WAV) as w:
            pcm = bytes(32000) + w.readframes(w.getnframes()) + bytes(64000)
        segments, spoke = [], False
        for i in range(0, len(pcm) - 1919, 1920):
            segments += vad.accept(pcm[i:i + 1920])
            spoke = spoke or vad.speech
        self.assertTrue(spoke)
        self.assertGreaterEqual(len(segments), 1)
        self.assertGreater(sum(len(s) for s in segments), 16000 * 2 * 5)     # >5 с речи из 11
        self.assertFalse(vad.speech)


if __name__ == "__main__":
    unittest.main()
