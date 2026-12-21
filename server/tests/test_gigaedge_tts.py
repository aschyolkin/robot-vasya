"""Переключение TTS, русский текст, отмена и необязательная проверка с весами GigaEdge."""

from __future__ import annotations

import asyncio
import os
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import AsyncMock, Mock, patch

import numpy as np
from fastapi.testclient import TestClient

from server.providers.silero_http import SileroHttpTts
from server.tts_service.app import SegmentIn, SileroEngine, VoiceConfig, create_app, create_engine
from server.tts_service.gigaedge import GigaEdgeEngine
from server.tts_service.gigaedge_text import MAX_PHRASE, phrases


class VoiceTest(unittest.TestCase):
    def test_silero_by_default_and_after_rollback(self) -> None:
        for env in ({}, {"VASYA_TTS_ENGINE": "silero", "VASYA_TTS_GIGAEDGE_VOICE": "old"}):
            with self.subTest(env=env), patch.dict(os.environ, env, clear=True), \
                    patch("server.tts_service.app.SileroEngine") as silero:
                cfg = VoiceConfig.from_env()
                self.assertEqual((cfg.engine, cfg.voice, cfg.semitones), ("silero", "eugene", 5))
                self.assertIs(create_engine(cfg), silero.return_value)
                silero.assert_called_once_with(cfg)

    def test_gigaedge_uses_independent_voice_and_model(self) -> None:
        env = {"VASYA_TTS_ENGINE": "gigaedge", "VASYA_TTS_GIGAEDGE_MODEL": "/test",
               "VASYA_TTS_SPEAKER": "eugene"}
        for voice in ("voice_1", "voice_2"):
            with self.subTest(voice=voice), patch.dict(os.environ, env, clear=True), \
                    patch("server.tts_service.gigaedge.GigaEdgeEngine") as engine:
                if voice == "voice_1":
                    os.environ["VASYA_TTS_GIGAEDGE_VOICE"] = voice
                cfg = VoiceConfig.from_env()
                self.assertEqual((cfg.voice, cfg.gigaedge_model), (voice, Path("/test")))
                self.assertIs(create_engine(cfg), engine.return_value)
                engine.assert_called_once_with(cfg)

    def test_mistyped_settings_fail_before_loading(self) -> None:
        for values in (dict(engine="other"), dict(engine="gigaedge", gigaedge_voice="eugene")):
            with self.subTest(values=values), self.assertRaises(ValueError):
                VoiceConfig(**values)

    def test_silero_still_receives_escaped_ssml(self) -> None:
        silero = SileroEngine.__new__(SileroEngine)
        silero.cfg = VoiceConfig()
        silero._run = Mock(return_value=b"12")
        segments = [SegmentIn(text="Вася & я", pitch_step=1), SegmentIn(break_ms=300)]
        self.assertEqual(silero.synthesize_segments(segments, Event()), b"12")
        silero._run.assert_called_once_with({"ssml_text":
            '<speak><prosody pitch="medium">Вася &amp; я</prosody> <break time="300ms"/></speak>'})


class GigaEdgeTest(unittest.TestCase):
    def test_normalization_and_long_text(self) -> None:
        self.assertEqual(list(phrases("В+ася, сейчас 14:35. Включить YouTube? Заряд 83%!")),
                         ["ва\u0301ся, сейчас четырнадцать тридцать пять.", "включить ютуб?", "заряд восемьдесят три процента!"])
        text = ("длинная фраза " * 20) + "ы" * 160
        chunks = list(phrases(text))
        self.assertTrue(all(len(chunk) <= MAX_PHRASE for chunk in chunks))
        self.assertEqual("".join(chunks).replace(" ", ""), text.replace(" ", ""))

    def setUp(self) -> None:
        self.engine = GigaEdgeEngine.__new__(GigaEdgeEngine)
        self.engine.stresser = Mock(mark=lambda text: text)
        self.engine._render = Mock(return_value=[b"12"])
        self.cfg = VoiceConfig(engine="gigaedge", gigaedge_voice="voice_1")

    def test_http_segments_and_health(self) -> None:
        with TestClient(create_app(lambda: self.engine, self.cfg)) as client:
            self.assertEqual(client.get("/health/ready").json(), {
                "status": "ok", "engine": "gigaedge", "voice": "voice_1", "sample_rate": 24000})
            provider = SileroHttpTts("http://tts:8001")
            self.addCleanup(asyncio.run, provider.close())
            body = provider.request_body("Вася. [пауза] Включить YouTube?")
            response = client.post("/v1/synthesize", json=body)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["x-sample-rate"], "24000")
            self.assertEqual(response.content, b"12" + bytes(14400) + b"12")
            self.assertEqual(self.engine._render.call_args.args[:3], ("включить ютуб?", 1, 1.0))
            self.assertEqual(client.post("/v1/synthesize", json={"text": "🤖"}).status_code, 422)

    def test_stop_discards_audio_and_skips_next_sentence(self) -> None:
        def render(text, pitch, speed, stop):
            yield b"12"
            stop.set()
        self.engine._render.side_effect = render
        pcm = self.engine.synthesize_segments([SegmentIn(text="Говорю. Ещё раз.")], Event())
        self.assertEqual(pcm, b"")
        self.engine._render.assert_called_once()

    def test_disconnect_stops_worker_and_allows_next_request(self) -> None:
        def render(text, pitch, speed, stop):
            if text == "стоп.":
                self.assertTrue(stop.wait(timeout=2))
            yield b"12"
        self.engine._render.side_effect = render
        with TestClient(create_app(lambda: self.engine, self.cfg)) as client:
            with patch("server.tts_service.app.Request.is_disconnected", AsyncMock(return_value=True)):
                self.assertEqual(client.post("/v1/synthesize", json={"text": "Стоп."}).status_code, 422)
            self.assertEqual(client.post("/v1/synthesize", json={"text": "Снова."}).content, b"12")


@unittest.skipUnless(os.getenv("VASYA_TEST_GIGAEDGE_MODEL"), "Не задан VASYA_TEST_GIGAEDGE_MODEL")
class GigaEdgeSmokeTest(unittest.TestCase):
    def test_both_voices_on_real_models(self) -> None:
        for i, voice in enumerate(("voice_1", "voice_2")):
            cfg = VoiceConfig(engine="gigaedge", gigaedge_voice=voice, threads=2,
                              gigaedge_model=Path(os.environ["VASYA_TEST_GIGAEDGE_MODEL"]))
            with self.subTest(voice=voice):
                engine = create_engine(cfg)
                self.assertEqual(engine.speaker.item(), i)
                self.assertEqual(engine.stresser.mark("ежик, включи свет."), "Ёжик, включИ свет.")
                with TestClient(create_app(lambda: engine, cfg)) as client:
                    response = client.post("/v1/synthesize", json={"text": "Сейчас 14:35. Включить YouTube?"})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.headers["content-type"], "audio/L16")
                    self.assertEqual(response.headers["x-sample-rate"], "24000")
                    audio = np.frombuffer(response.content, dtype="<i2")
                    self.assertGreater(len(audio), 24000)
                    self.assertGreater(np.abs(audio).max(), 100)
