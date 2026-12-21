"""server/02: ASR-сервис (заглушка движка) и HTTP-провайдер API (httpx.MockTransport).

Настоящая модель — только если задан VASYA_TEST_ASR_MODEL_DIR (каталог GigaAM v2) и стоит sherpa-onnx.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
import unittest
import wave
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from server.asr_service.app import AsrConfig, create_app
from server.providers.sherpa_http import AsrError, SherpaHttpAsr

HDR = {"X-Sample-Rate": "16000"}


class FakeEngine:
    def __init__(self, text: str = "вася какая погода завтра", delay: float = 0.0, fail: bool = False):
        self.text, self.delay, self.fail = text, delay, fail
        self.calls: list[int] = []

    def transcribe(self, pcm: bytes) -> str:
        self.calls.append(len(pcm))
        time.sleep(self.delay)
        if self.fail and len(self.calls) > 1:          # пробное распознавание при старте проходит
            raise RuntimeError("boom")
        return self.text


def service(engine: FakeEngine, **cfg) -> TestClient:
    return TestClient(create_app(lambda: engine, AsrConfig(**cfg)))


class ServiceTest(unittest.TestCase):
    def test_transcribe_and_ready(self) -> None:
        eng = FakeEngine()
        with service(eng) as c:
            self.assertEqual(c.get("/health/ready").status_code, 200)
            r = c.post("/v1/transcribe", content=bytes(32000), headers=HDR)
            self.assertEqual(r.status_code, 200)
            body = r.json()
            self.assertEqual((body["text"], body["language"], body["audio_duration_seconds"]),
                             ("вася какая погода завтра", "ru", 1.0))
            self.assertEqual(eng.calls, [16000, 32000])        # пробная тишина + запрос

    def test_invalid_audio(self) -> None:
        with service(FakeEngine(), max_audio_s=1.0) as c:
            self.assertEqual(c.post("/v1/transcribe", content=bytes(100)).status_code, 422)   # без частоты
            self.assertEqual(c.post("/v1/transcribe", content=bytes(100),
                                    headers={"X-Sample-Rate": "8000"}).status_code, 422)
            self.assertEqual(c.post("/v1/transcribe", content=b"", headers=HDR).status_code, 422)
            self.assertEqual(c.post("/v1/transcribe", content=bytes(101), headers=HDR).status_code, 422)
            self.assertEqual(c.post("/v1/transcribe", content=bytes(32002), headers=HDR).status_code, 413)

    def test_model_error_hidden(self) -> None:
        with service(FakeEngine(fail=True)) as c:
            r = c.post("/v1/transcribe", content=bytes(3200), headers=HDR)
            self.assertEqual((r.status_code, r.json()["detail"]), (500, "model_error"))

    def test_one_job_at_a_time(self) -> None:
        eng = FakeEngine(delay=0.3)
        app = create_app(lambda: eng, AsrConfig(queue_timeout_s=0.05))
        with TestClient(app) as c:
            codes: list[int] = []
            ts = [threading.Thread(target=lambda: codes.append(
                c.post("/v1/transcribe", content=bytes(3200), headers=HDR).status_code)) for _ in range(2)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            self.assertEqual(sorted(codes), [200, 503])          # второй не дождался очереди


class FixesTest(unittest.TestCase):
    def test_english_names(self) -> None:
        from server.services.asr_fixes import fix_asr_text
        for src, want in (("как поставить ке де е на фри сд", "как поставить KDE на FreeBSD"),
                          ("как поставить кде на фри б е", "как поставить KDE на FreeBSD"),
                          ("фри бэ эс дэ и ка дэ э", "FreeBSD и KDE"),
                          ("какая погода в туле", "какая погода в туле"),
                          ("сдать кедры", "сдать кедры")):
            self.assertEqual(fix_asr_text(src), want, src)


class ProviderTest(unittest.TestCase):
    def run_with(self, handler, pcm: bytes = bytes(3200), rate: int = 16000):
        async def go():
            asr = SherpaHttpAsr("http://asr:8002/", transport=httpx.MockTransport(handler))
            try:
                return await asr.transcribe(pcm, rate)
            finally:
                await asr.close()
        return asyncio.run(go())

    def test_request_and_text(self) -> None:
        seen: list[httpx.Request] = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen.append(req)
            return httpx.Response(200, json={"text": "  вася привет ", "model_id": "gigaam"})
        self.assertEqual(self.run_with(handler), "вася привет")
        self.assertEqual(str(seen[0].url), "http://asr:8002/v1/transcribe")
        self.assertEqual((seen[0].headers["x-sample-rate"], len(seen[0].content)), ("16000", 3200))

    def test_errors_normalized(self) -> None:
        cases = [(lambda r: httpx.Response(413), "invalid_audio"),
                 (lambda r: httpx.Response(503), "unavailable"),
                 (lambda r: httpx.Response(500, text="Traceback"), "model_error"),
                 (lambda r: httpx.Response(200, text="<html>"), "model_error"),
                 (lambda r: httpx.Response(200, json={"text": 5}), "model_error")]
        for handler, code in cases:
            with self.assertRaises(AsrError) as cm:
                self.run_with(handler)
            self.assertEqual(cm.exception.code, code)

        def down(req):
            raise httpx.ConnectError("down")

        def slow(req):
            raise httpx.ReadTimeout("slow")
        for handler, code in ((down, "unavailable"), (slow, "timeout")):
            with self.assertRaises(AsrError) as cm:
                self.run_with(handler)
            self.assertEqual(cm.exception.code, code)
        with self.assertRaises(AsrError):
            self.run_with(lambda r: httpx.Response(200, json={"text": ""}), rate=24000)

    def test_silence_no_request(self) -> None:
        def handler(req):
            raise AssertionError("не должно быть запроса")
        self.assertEqual(self.run_with(handler, pcm=b""), "")


MODEL_DIR = os.environ.get("VASYA_TEST_ASR_MODEL_DIR", "")


@unittest.skipUnless(MODEL_DIR, "VASYA_TEST_ASR_MODEL_DIR не задан — настоящая модель не проверена")
class RealModelTest(unittest.TestCase):
    def test_example_wav(self) -> None:
        from server.asr_service.app import SherpaEngine
        d = Path(MODEL_DIR)
        eng = SherpaEngine(AsrConfig(model_dir=d, threads=4))
        with wave.open(str(d / "test_wavs" / "example.wav")) as w:
            pcm = w.readframes(w.getnframes())
        text = eng.transcribe(pcm)
        self.assertIn("лукоморья дуб зеленый", text)
        self.assertEqual(eng.transcribe(bytes(16000)), "")       # тишина


if __name__ == "__main__":
    unittest.main()
