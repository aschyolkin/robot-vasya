"""Проверка выбора движка в API, ASR-сервисе и итоговом Compose."""

import asyncio
import threading
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from server.asr_service.app import AsrConfig, create_app, load_engine
from server.providers.mock import build
from server.providers.sherpa_http import AsrError, SherpaHttpAsr
from server.tests.test_asr import FakeEngine

DEPLOY = Path(__file__).parents[1] / "deploy"


class ModelSelectionTest(unittest.IsolatedAsyncioTestCase):
    async def test_http_selection(self) -> None:
        for name in ("gigaam4", "openramble"):
            with self.subTest(name=name), patch.dict(os.environ, {"VASYA_ASR_PROVIDER": name}, clear=True):
                cfg = AsrConfig.from_env()
                with patch("server.asr_service.alternatives.load_alternative", return_value=FakeEngine()) as load:
                    with TestClient(create_app(lambda: load_engine(cfg), cfg)) as client:
                        load.assert_called_once_with(name, Path("/models") / name, 4)
                        self.assertEqual(client.get("/health/ready").json()["provider"], name)
                        result = client.post("/v1/transcribe", content=bytes(32000),
                                             headers={"X-Sample-Rate": "16000"})
                        self.assertEqual(result.json()["provider"], name)
                provider = build(name, "mock", "mock", asr_url="http://vasya-asr:8002").asr
                self.addAsyncCleanup(provider.close)
                self.assertEqual(provider.name, name)
                with self.assertRaises(SystemExit):
                    build(name, "mock", "mock", asr_url="ws://wrong")

    async def test_cancel_keeps_engine_busy(self) -> None:
        entered = threading.Event()
        release = threading.Event()

        class BlockingEngine:
            def transcribe(self, pcm: bytes) -> str:
                if pcm == bytes(3200):
                    entered.set()
                    release.wait(5)
                return "готово"

        app = create_app(BlockingEngine, AsrConfig(queue_timeout_s=0.05))
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://asr", headers={"X-Sample-Rate": "16000"}) as client:
                task = asyncio.create_task(client.post("/v1/transcribe", content=bytes(3200)))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                    response = await client.post("/v1/transcribe", content=bytes(6400))
                    self.assertEqual(response.status_code, 503)
                finally:
                    release.set()

    def test_short_gigaam_frame(self) -> None:
        with TestClient(create_app(FakeEngine, AsrConfig(provider="gigaam4"))) as client:
            response = client.post("/v1/transcribe", content=bytes(32), headers={"X-Sample-Rate": "16000"})
            self.assertEqual(response.status_code, 422)

    async def test_mismatched_model(self) -> None:
        transport = httpx.MockTransport(lambda req: httpx.Response(
            200, json={"provider": "openramble", "text": "ок"}))
        provider = SherpaHttpAsr("http://vasya-asr:8002", transport=transport, provider="gigaam4")
        self.addAsyncCleanup(provider.close)
        self.assertFalse(await provider.ready())
        with self.assertRaises(AsrError):
            await provider.transcribe(bytes(32000), 16000)

    def test_bad_provider(self) -> None:
        result = subprocess.run([DEPLOY / "render-asr.sh", "unknown", "test"], capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(result.stdout)

    @unittest.skipUnless(shutil.which("docker"), "нужен docker compose")
    def test_rendered_compose(self) -> None:
        for name in ("tinyasr", "gigaam4", "openramble"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                source = subprocess.check_output([DEPLOY / "render-asr.sh", name, "test"], text=True)
                env = Path(tmp) / "empty.env"
                env.touch()
                compose = Path(tmp) / "compose.yaml"
                compose.write_text(source.replace("/mnt/data/apps/vasya/secrets/vasya.env", str(env)))
                config = subprocess.check_output(["docker", "compose", "-f", compose, "config", "--format", "json"])
                services = json.loads(config)["services"]
                service = "vasya-tinyasr" if name == "tinyasr" else "vasya-asr"
                self.assertEqual(set(services), {"api", "tts", service})
                self.assertEqual(set(services[service]["networks"]), {"speech"})
                self.assertFalse(services[service].get("ports"))
                self.assertEqual(services["api"]["depends_on"][service]["condition"], "service_healthy")
                api = services["api"]["environment"]
                self.assertEqual(api["VASYA_ASR_PROVIDER"], name)
                if name != "tinyasr":
                    self.assertEqual(api["VASYA_ASR_URL"], "http://vasya-asr:8002")
                    self.assertEqual(services[service]["image"], f"vasya-{name}:test")
