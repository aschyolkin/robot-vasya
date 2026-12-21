"""HTTP/WS-уровень: рукопожатие, отказы, изоляция и вытеснение сессий, health/status, e2e-сценарий."""

from __future__ import annotations

import asyncio
import json
import socket
import unittest
import warnings
from pathlib import Path

warnings.filterwarnings("ignore", message=".*httpx.*")

from fastapi.testclient import TestClient  # noqa: E402
from starlette.testclient import WebSocketDenialResponse  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

from server.api.main import WS_PATH, create_app  # noqa: E402
from server.protocol.xiaozhi_v1 import (CLOSE_HELLO_TIMEOUT, CLOSE_PROTOCOL_ERROR,  # noqa: E402
                                        CLOSE_REPLACED)
from server.providers.mock import MockAsr, MockLlm, MockTts  # noqa: E402
from server.services.providers import Providers  # noqa: E402
from server.tests.helpers import (TOKEN, headers, hello_dict, listen, settings,  # noqa: E402
                                  speech_packets)

ROOT = Path(__file__).resolve().parents[2]


def ids():
    n = iter(range(1, 1000))
    return lambda: f"sess-{next(n):04d}"


class ApiTest(unittest.TestCase):
    def client(self, providers: Providers | None = None, **kw) -> TestClient:
        app = create_app(settings(**kw), providers, session_id_factory=ids())
        c = TestClient(app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        return c

    def connect(self, c: TestClient, **hdr):
        return c.websocket_connect(WS_PATH, headers=headers(**hdr))

    def test_handshake_and_cycle(self) -> None:
        c = self.client()
        with self.connect(c) as ws:
            ws.send_text(json.dumps(hello_dict()))
            hello = ws.receive_json()
            self.assertEqual(hello, {"type": "hello", "transport": "websocket",
                                     "session_id": "sess-0001",
                                     "audio_params": {"format": "opus", "sample_rate": 24000,
                                                      "channels": 1, "frame_duration": 60}})
            ws.send_text(listen("start", mode="manual"))
            for p in speech_packets(5):
                ws.send_bytes(p)
            ws.send_text(listen("stop"))
            got, audio = [], 0
            while not got or got[-1] != "tts:stop":
                m = ws.receive()
                if m.get("bytes") is not None:
                    audio += 1
                else:
                    d = json.loads(m["text"])
                    got.append(d["type"] + (":" + d["state"] if "state" in d else ""))
            self.assertEqual(got, ["stt", "llm", "tts:start", "tts:sentence_start",
                                   "tts:sentence_start", "tts:stop"])
            self.assertEqual(audio, 60)
            status = c.get("/api/v1/status", headers={"Authorization": f"Bearer {TOKEN}"}).json()
            self.assertEqual(status["sessions"][0]["state"], "IDLE")
            self.assertNotIn("timing_ms", status["sessions"][0])
            self.assertNotIn("dev-1", json.dumps(status))
        self.assertEqual(c.app.state.vasya.sessions.sessions(), [])   # cleanup после обрыва

    def test_warm_cache_and_turn_metrics(self) -> None:
        providers = Providers(MockAsr("Приватный вопрос"), MockLlm(), MockTts(0.06))
        cfg = settings(timing=True, tts_cache_bytes=65536, tts_profile="mock-24k")
        app = create_app(cfg, providers, session_id_factory=ids())
        with TestClient(app) as c:
            cache = providers.speech_cache
            self.wait(lambda: cache.stats()["entries"] == len(cache.phrases))
            with self.connect(c) as ws:
                ws.send_text(json.dumps(hello_dict()))
                session = ws.receive_json()["session_id"]
                ws.send_text(listen("start", mode="manual"))
                ws.send_bytes(speech_packets(1)[0])
                ws.send_text(listen("stop"))
                while True:
                    message = ws.receive()
                    if message.get("text") and json.loads(message["text"]).get("state") == "stop":
                        break
                status = c.get("/api/v1/status", headers={"Authorization": f"Bearer {TOKEN}"}).json()
                row = status["sessions"][0]
                self.assertEqual(row["session_id"], session)
                self.assertIn("first_audio", row["timing_ms"])
                self.assertGreater(status["tts_cache"]["bytes"], 0)
                self.assertNotIn("Приватный", json.dumps(status, ensure_ascii=False))
        self.assertEqual(cache.size, 0)

    def test_denied_before_accept(self) -> None:
        c = self.client()
        cases = [({"Authorization": "Bearer wrong"}, 401), ({"Authorization": None}, 401),
                 ({"Authorization": f"Basic {TOKEN}"}, 401), ({"Protocol-Version": "2"}, 400),
                 ({"Device-Id": None}, 400), ({"Client-Id": "bad id!"}, 400)]
        for hdr, code in cases:
            with self.subTest(hdr=hdr):
                with self.assertRaises(WebSocketDenialResponse) as cm:
                    with self.connect(c, **hdr):
                        pass
                self.assertEqual(cm.exception.status_code, code)

    def test_animation_negotiation_and_sequence_restart_on_reconnect(self) -> None:
        c = self.client(Providers(MockAsr(), MockLlm(), MockTts(0.06)))
        for animation in (True, False, True):
            with self.subTest(animation=animation), self.connect(c) as ws:
                hello = hello_dict()
                hello["features"]["animation"] = animation
                ws.send_text(json.dumps(hello))
                sid = ws.receive_json()["session_id"]
                ws.send_text(listen("start", sid=sid, mode="manual"))
                ws.send_bytes(speech_packets(1)[0])
                ws.send_text(listen("stop", sid=sid))
                self.assertEqual([ws.receive_json()["type"] for _ in range(2)], ["stt", "llm"])
                self.assertEqual(ws.receive_json()["state"], "start")
                for i in (1, 2):
                    sentence = ws.receive_json()
                    self.assertEqual(sentence["state"], "sentence_start")
                    if animation:
                        self.assertEqual(sentence["direction"]["id"], i)
                    else:
                        self.assertNotIn("direction", sentence)
                    self.assertTrue(ws.receive_bytes())
                self.assertEqual(ws.receive_json()["state"], "stop")

    def test_no_token_configured(self) -> None:
        c = self.client(auth_token="")
        with self.assertRaises(WebSocketDenialResponse) as cm:
            with self.connect(c, Authorization="Bearer "):
                pass
        self.assertEqual(cm.exception.status_code, 503)
        self.assertEqual(c.get("/health/ready").status_code, 503)

    def test_bad_hello(self) -> None:
        c = self.client()
        bad = [hello_dict(sample_rate=24000), hello_dict(frame_duration=50),
               hello_dict(channels=2), hello_dict(format="pcm"),
               dict(hello_dict(), version=2), dict(hello_dict(), transport="mqtt"),
               {"type": "listen", "state": "start", "mode": "manual", "session_id": ""}]
        for h in bad:
            with self.subTest(h=h), self.connect(c) as ws:
                ws.send_text(json.dumps(h))
                with self.assertRaises(WebSocketDisconnect) as cm:
                    ws.receive_text()
                self.assertEqual(cm.exception.code, CLOSE_PROTOCOL_ERROR)
        with self.connect(c) as ws:
            ws.send_text('{"type": "hello",')
            with self.assertRaises(WebSocketDisconnect):
                ws.receive_text()

    def test_binary_before_hello(self) -> None:
        c = self.client()
        with self.connect(c) as ws:
            ws.send_bytes(b"\xf8\xff\xfe")
            with self.assertRaises(WebSocketDisconnect) as cm:
                ws.receive_text()
            self.assertEqual(cm.exception.code, CLOSE_PROTOCOL_ERROR)

    def test_hello_timeout(self) -> None:
        c = self.client(hello_timeout_s=0.2)
        with self.connect(c) as ws:
            with self.assertRaises(WebSocketDisconnect) as cm:
                ws.receive_text()
            self.assertEqual(cm.exception.code, CLOSE_HELLO_TIMEOUT)

    def test_isolation_and_replacement(self) -> None:
        c = self.client()
        with self.connect(c, **{"Device-Id": "dev-a"}) as a, \
                self.connect(c, **{"Device-Id": "dev-b"}) as b:
            a.send_text(json.dumps(hello_dict()))
            sa = a.receive_json()["session_id"]
            b.send_text(json.dumps(hello_dict()))
            sb = b.receive_json()["session_id"]
            self.assertNotEqual(sa, sb)
            a.send_text(listen("start", sid=sa, mode="manual"))
            mgr = c.app.state.vasya.sessions
            b.send_text(listen("stop", sid=sb))   # чужие события не влияют на соседа
            a.send_text(listen("start", sid=sb, mode="manual"))  # чужой session_id — игнор
            self.wait(lambda: mgr.get("dev-a") and mgr.get("dev-a").controller.state.value
                      == "LISTENING")
            self.assertEqual(mgr.get("dev-b").controller.state.value, "IDLE")
            with self.connect(c, **{"Device-Id": "dev-a"}) as a2:  # то же устройство заново
                a2.send_text(json.dumps(hello_dict()))
                s2 = a2.receive_json()["session_id"]
                with self.assertRaises(WebSocketDisconnect) as cm:
                    a.receive_text()
                self.assertEqual(cm.exception.code, CLOSE_REPLACED)
                self.assertEqual(mgr.get("dev-a").session_id, s2)
                self.assertEqual(len(mgr.sessions()), 2)

    def test_provider_down_api_alive(self) -> None:
        c = self.client(Providers(MockAsr(fail=True), MockLlm(), MockTts()))
        self.assertEqual(c.get("/health/live").status_code, 200)
        r = c.get("/health/ready")
        self.assertEqual((r.status_code, r.json()["checks"]["asr"]), (503, False))
        self.assertNotIn(TOKEN, r.text)
        with self.connect(c) as ws:
            ws.send_text(json.dumps(hello_dict()))
            sid = ws.receive_json()["session_id"]
            ws.send_text(listen("start", sid=sid, mode="manual"))
            ws.send_bytes(speech_packets(1)[0])
            ws.send_text(listen("stop", sid=sid))
            types = [ws.receive_json()["type"] for _ in range(3)]
            self.assertEqual(types, ["alert", "tts", "tts"])

    def wait(self, cond, timeout: float = 2.0) -> None:
        import time
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if cond():
                return
            time.sleep(0.01)
        self.fail("условие не выполнилось")


class SimulatorE2ETest(unittest.IsolatedAsyncioTestCase):
    """Настоящий клиент-симулятор (websockets) против uvicorn: сценарий full_cycle байт в байт."""

    async def test_full_cycle_scenario(self) -> None:
        import uvicorn

        from protocol import scenario as sc
        from protocol.simulator import run_client

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        app = create_app(settings(), session_id_factory=lambda: "sess-0001")
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", ws_max_size=65536,
                                               lifespan="on"))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            while not server.started:
                await asyncio.sleep(0.01)
            scen = sc.load(ROOT / "tests/fixtures/protocol/scenarios/full_cycle.json")
            report = await run_client(f"ws://127.0.0.1:{port}{WS_PATH}", scen, token=TOKEN,
                                      time_scale=0.0, step_timeout=5.0)
            self.assertTrue(report.ok, report.errors)
            self.assertEqual(report.audio_received, 60)
        finally:
            server.should_exit = True
            await task
            sock.close()


if __name__ == "__main__":
    unittest.main()
