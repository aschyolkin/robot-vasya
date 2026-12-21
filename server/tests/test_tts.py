"""TTS (server/03): провайдер API (нормализация + HTTP) и сервис tts_service без torch (фейковый движок)."""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
import unittest
import wave
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from server.providers.silero_http import SileroHttpTts
from server.tts_service.app import VoiceConfig, create_app, pitch_shift, ssml_for

RATE = 24000


def pcm_response(n: int = 2400, rate: int = RATE, ctype: str = "audio/L16") -> httpx.Response:
    return httpx.Response(200, content=b"\x01\x00" * n, headers={"content-type": ctype, "x-sample-rate": str(rate)})


class ProviderTest(unittest.TestCase):
    def run_with(self, handler, text: str = "Сейчас 14:35"):
        sent = []

        def wrap(request: httpx.Request) -> httpx.Response:
            sent.append(request)
            return handler(request)

        tts = SileroHttpTts("http://tts:8001", transport=httpx.MockTransport(wrap))
        try:
            return asyncio.run(tts.synthesize(text)), sent
        finally:
            asyncio.run(tts.close())

    def test_text_is_normalized_before_sending(self) -> None:
        pcm, sent = self.run_with(lambda r: pcm_response(), "О да, гениальная идея. YouTube в 14:35, 83%")
        body = json.loads(sent[0].content)["text"]
        self.assertEqual(str(sent[0].url), "http://tts:8001/v1/synthesize")
        self.assertIsNone(re.search(r"[0-9A-Za-z]", body), body)
        self.assertTrue(body.startswith("О! Да. Гениальная идея."), body)
        self.assertEqual(len(pcm), 4800)

    def test_bad_responses_raise(self) -> None:
        for resp in (httpx.Response(500), pcm_response(rate=22050), pcm_response(ctype="audio/wav"),
                     httpx.Response(200, content=b"\x01", headers={"content-type": "audio/L16",
                                                                    "x-sample-rate": str(RATE)})):
            with self.subTest(status=resp.status_code, h=dict(resp.headers)):
                with self.assertRaises(RuntimeError):
                    self.run_with(lambda r, resp=resp: resp)

    def test_empty_text_no_request(self) -> None:
        pcm, sent = self.run_with(lambda r: pcm_response(), "   ")
        self.assertEqual((pcm, sent), (b"", []))

    def test_ready(self) -> None:
        async def check(status: int) -> bool:
            tts = SileroHttpTts("http://tts:8001",
                                transport=httpx.MockTransport(lambda r: httpx.Response(status)))
            try:
                return await tts.ready()
            finally:
                await tts.close()
        self.assertTrue(asyncio.run(check(200)))
        self.assertFalse(asyncio.run(check(503)))


class FakeEngine:
    sample_rate = RATE

    def __init__(self) -> None:
        self.texts: list[str] = []
        self.fail = False

    def synthesize(self, text: str) -> bytes:
        self.texts.append(text)
        if self.fail:
            raise RuntimeError("секретный текст фразы")
        return b"\x00\x01" * 100


class ServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = FakeEngine()
        self.cfg = VoiceConfig(max_chars=50)

    def client(self) -> TestClient:
        return TestClient(create_app(lambda: self.engine, self.cfg))

    def test_synthesize_and_warmup(self) -> None:
        with self.client() as c:
            self.assertEqual(c.get("/health/ready").status_code, 200)
            r = c.post("/v1/synthesize", json={"text": "Привет."})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.headers["content-type"], "audio/L16")
            self.assertEqual(r.headers["x-sample-rate"], str(RATE))
            self.assertEqual(len(r.content), 200)
        self.assertEqual(self.engine.texts, ["Готово.", "Привет."])   # пробный синтез при старте

    def test_limits_and_errors(self) -> None:
        with self.client() as c:
            self.assertEqual(c.post("/v1/synthesize", json={"text": ""}).status_code, 422)
            self.assertEqual(c.post("/v1/synthesize", json={"text": "   "}).status_code, 422)
            self.assertEqual(c.post("/v1/synthesize", json={"text": "а" * 51}).status_code, 413)
            self.engine.fail = True
            with self.assertLogs("tts", "ERROR") as logs:
                r = c.post("/v1/synthesize", json={"text": "Привет."})
            self.assertEqual(r.status_code, 500)
            self.assertNotIn("секретный", " ".join(logs.output))   # текст исключения в лог не попал


class VoiceChainTest(unittest.TestCase):
    def test_ssml_escapes_text(self) -> None:
        self.assertEqual(ssml_for("a < b & c", "low"),
                         '<speak><prosody pitch="low">a &lt; b &amp; c</prosody></speak>')
        self.assertIsNone(ssml_for("текст", ""))

    def test_pitch_shift_calls_rubberband(self) -> None:
        calls = []

        def fake_run(cmd, **kw):
            calls.append(cmd)
            src, dst = Path(cmd[-2]), Path(cmd[-1])
            with wave.open(str(src)) as w, wave.open(str(dst), "wb") as o:
                o.setparams(w.getparams()); o.writeframes(w.readframes(w.getnframes())[::-1])
            return subprocess.CompletedProcess(cmd, 0)

        pcm = bytes(range(10))
        out = pitch_shift(pcm, RATE, 5, "shifted", run=fake_run)
        self.assertEqual(calls[0][:4], ["rubberband", "--quiet", "--pitch", "5"])
        self.assertNotIn("--formant", calls[0])
        self.assertEqual(out, pcm[::-1])
        pitch_shift(pcm, RATE, 5, "preserved", run=fake_run)
        self.assertIn("--formant", calls[1])
        self.assertEqual(pitch_shift(pcm, RATE, 0, "shifted", run=fake_run), pcm)
        self.assertEqual(len(calls), 2)



class QuestionIntonationTest(unittest.TestCase):
    """Вопрос — на ступень выше базового (иначе в pitch=low вопросительный подъём не слышен)."""

    def body(self, text: str):
        return SileroHttpTts("http://tts:8001").request_body(text)

    def test_statement_unchanged(self) -> None:
        self.assertEqual(self.body("Привет, кожаный мешок."), {"text": "Привет, кожаный мешок."})

    def test_questions_raised_statements_not(self) -> None:
        segs = self.body("Серьёзно? Доволен? Ну и ладно.")["segments"]
        self.assertEqual([(s["text"], s["pitch_step"]) for s in segs],
                         [("Серьёзно?", 1), ("Доволен?", 1), ("Ну и ладно.", 0)])

    def test_question_with_markup_and_pause(self) -> None:
        segs = self.body("Ладно. Ты {+серьёзно} это [пауза] спросил? {-Иди спать.}")["segments"]
        self.assertEqual([(s.get("text"), s.get("pitch_step"), s.get("break_ms")) for s in segs],
                         [("Ладно.", 0, None), ("Ты", 1, None), ("серьёзно", 3, None), ("это", 1, None),
                          (None, None, 300), ("спросил?", 1, None), ("Иди спать.", -1, None)])


if __name__ == "__main__":
    unittest.main()
