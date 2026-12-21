"""Сетевой клиент (ТЗ client/03 «Тестирование»): mock-сервер на websockets + e2e против FastAPI.

Нужен пакет websockets (на приставке — python3-websockets) и libopus. Без них тесты пропускаются
с понятной причиной; e2e с настоящим сервером — только где есть fastapi/uvicorn (ПК).
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import socket
import sys
import tempfile
import unittest
from array import array
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

from core.states import PROTOCOL_ROOT, AssistantState  # noqa: E402
from face.adapter import FaceAdapter, resolve_caption  # noqa: E402
from protocol_events import FaceEventDispatcher  # noqa: E402

try:
    import websockets  # noqa: F401
    from websockets.asyncio.server import serve
    HAVE_WS = True
except ImportError:  # приставка без python3-websockets
    HAVE_WS = False

try:
    from protocol import opus
    HAVE_OPUS = opus.available()
except ImportError:
    HAVE_OPUS = False

if HAVE_WS and HAVE_OPUS:
    from net.audio import TestUplink, pcm_level
    from net.client import LimitedLog, VasyaClient, backoff_delay
    from net.config import ClientConfig, ConfigError

logging.getLogger("net").addHandler(logging.NullHandler())   # без lastResort-шума в выводе тестов
S = AssistantState
TOKEN = "test-token-123"
LIVE = unittest.skipUnless(HAVE_WS and HAVE_OPUS, "нужны websockets и libopus")


class Recorder(FaceEventDispatcher):
    """Диспетчер, запоминающий историю состояний и уровни рта."""

    def __init__(self) -> None:
        self.states: list[AssistantState] = []
        self.levels: list[tuple[AssistantState, float]] = []
        super().__init__(FaceAdapter())
        self.states.append(self.state)

    def _apply(self, event) -> None:
        super()._apply(event)
        if self.states[-1] is not self.state:
            self.states.append(self.state)

    def on_audio_level(self, level: float) -> None:
        self.levels.append((self.state, level))
        super().on_audio_level(level)

    @property
    def caption(self) -> str | None:
        return resolve_caption(self.adapter.snapshot())


def tone_packets(n: int, rate: int = 24000, frame_ms: int = 60) -> list[bytes]:
    enc = opus.OpusEncoder(rate, frame_ms)
    samples = rate * frame_ms // 1000
    out = []
    for i in range(n):
        pcm = array("h", (int(12000 * math.sin(2 * math.pi * 300 * (i * samples + k) / rate))
                          for k in range(samples)))
        out.append(enc.encode(pcm.tobytes()))
    enc.close()
    return out


class Conn:
    """Одно соединение с mock-сервером: чтение кадров с подсчётом аудио."""

    def __init__(self, ws) -> None:
        self.ws = ws
        self.headers = ws.request.headers   # без учёта регистра
        self.path = ws.request.path
        self.received: list[dict] = []
        self.audio: list[bytes] = []
        self.audio_after_stop = 0
        self._stopped = False

    async def next_json(self, timeout: float = 3.0) -> dict:
        while True:
            frame = await asyncio.wait_for(self.ws.recv(), timeout)
            if isinstance(frame, bytes):
                self.audio.append(frame)
                if self._stopped:
                    self.audio_after_stop += 1
                continue
            msg = json.loads(frame)
            self.received.append(msg)
            if msg.get("type") == "listen" and msg.get("state") == "stop" or msg.get("type") == "abort":
                self._stopped = True
            return msg

    async def hello(self, sid: str) -> dict:
        h = await self.next_json()
        await self.send({"type": "hello", "transport": "websocket", "session_id": sid,
                         "audio_params": {"format": "opus", "sample_rate": 24000, "channels": 1,
                                          "frame_duration": 60}})
        return h

    async def send(self, d: dict) -> None:
        await self.ws.send(json.dumps(d, ensure_ascii=False))

    async def drain(self, timeout: float = 0.3) -> None:
        """Дочитать, что клиент ещё пришлёт (до тишины или закрытия)."""
        try:
            while True:
                await self.next_json(timeout)
        except (asyncio.TimeoutError, websockets.ConnectionClosed):
            pass


class MockServer:
    def __init__(self, handler) -> None:
        self.handler = handler
        self.conns: list[Conn] = []
        self.rejected = 0

    def process_request(self, connection, request):
        if request.headers.get("Authorization") != f"Bearer {TOKEN}":
            self.rejected += 1
            return connection.respond(401, "bad token\n")
        return None

    async def _handle(self, ws) -> None:
        conn = Conn(ws)
        self.conns.append(conn)
        try:
            await self.handler(conn, len(self.conns))
        except websockets.ConnectionClosed:
            pass

    async def __aenter__(self) -> "MockServer":
        self.server = await serve(self._handle, "127.0.0.1", 0, process_request=self.process_request,
                                  compression=None)
        port = self.server.sockets[0].getsockname()[1]
        self.url = f"ws://127.0.0.1:{port}/xiaozhi/v1/"
        return self

    async def __aexit__(self, *exc) -> None:
        self.server.close()
        await self.server.wait_closed()


async def wait_for(cond, timeout: float = 3.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not cond():
        if loop.time() > end:
            raise AssertionError("условие не выполнилось")
        await asyncio.sleep(0.01)


async def hold(conn: Conn) -> None:
    """Держать соединение, пока клиент не закроет."""
    await conn.ws.wait_closed()


@LIVE
class AnimationSessionTest(unittest.IsolatedAsyncioTestCase):
    """Настоящие hello/Opus и диспетчер без сетевого сокета."""

    async def start(self, *, animation: bool = True, visemes: bool = True,
                    playback: str = "") -> None:
        self.adapter = FaceAdapter(animation_enabled=animation, visemes_enabled=visemes)
        self.adapter.set_direction = Mock(wraps=self.adapter.set_direction)
        self.adapter.set_articulation = Mock(wraps=self.adapter.set_articulation)
        self.rec = FaceEventDispatcher(self.adapter, initial=S.CONNECTING)
        cfg = ClientConfig(url="ws://127.0.0.1:1/x", token=TOKEN, device_id="d", client_id="c",
                           playback=playback)
        self.client = VasyaClient(cfg, self.rec)
        self.ws = AsyncMock()
        self.ws.recv.return_value = json.dumps({
            "type": "hello", "session_id": "s", "transport": "websocket",
            "audio_params": {"format": "opus", "sample_rate": 24000,
                             "channels": 1, "frame_duration": 60}})
        hello = await self.client._handshake(self.ws)
        features = json.loads(self.ws.send.await_args.args[0])["features"]
        expected = {"mcp": False, "aec": False}
        if playback:
            expected["playback"] = True
        if animation:
            expected["animation"] = True
        elif visemes:
            expected["interruption"] = True
        self.assertEqual(features, expected)
        self.client._start_session(self.ws, hello)
        self.addAsyncCleanup(self.client._end_session)
        await self.tts("start")

    async def tts(self, state: str, **fields) -> None:
        await self.client._on_text(json.dumps({"session_id": "s", "type": "tts", "state": state, **fields}))

    async def sentence(self, index: int, gesture: str = "nod") -> None:
        await self.tts("sentence_start", text=f"Фраза {index}", direction={
            "id": index, "emotion": "happy", "gesture": gesture, "intensity": 0.7})

    async def marker(self, event: str, **fields) -> None:
        await self.client._on_text(json.dumps({"session_id": "s", "type": "custom", "payload": {
            "namespace": "playback", "event": event, "version": 1, "request_id": "7", **fields}}))

    def played(self) -> list[dict]:
        return [json.loads(call.args[0])["payload"] for call in self.ws.send.await_args_list
                if json.loads(call.args[0])["type"] == "custom"]

    async def test_played_after_eof_without_animation(self) -> None:
        with patch("net.client.playback_command", return_value=["cat"]):
            await self.start(animation=False, visemes=False, playback="pipewire")
        await self.marker("start")
        packet = tone_packets(1)[0]
        for index in (1, 2):
            await self.sentence(index)
            self.client._on_binary(packet)
            await self.marker("sentence_end", sentence_id=index, request_id="8")
            await self.marker("sentence_end", sentence_id=True)
            await self.marker("sentence_end", sentence_id=index)
            await self.marker("sentence_end", sentence_id=index)
        await self.tts("stop")
        self.assertIs(self.rec.state, S.SPEAKING)
        self.assertEqual(self.played(), [])
        await asyncio.wait_for(self.client._finish_task, 2)
        self.assertIs(self.rec.state, S.IDLE)
        self.assertIsNone(self.client._player._proc)
        self.assertEqual(self.played(), [{"namespace": "playback", "event": "played",
                                         "request_id": "7", "version": 1, "sentence_id": i}
                                        for i in (1, 2)])
        self.assertGreater(self.client._quiet_until, asyncio.get_running_loop().time())

    async def test_final_level_waits_for_player_exit(self) -> None:
        with patch("net.client.playback_command", return_value=["cat"]):
            await self.start(playback="pipewire")
        player = self.client._player
        finish = player.finish
        release = asyncio.Event()

        async def drain() -> bool:
            await release.wait()
            return await finish()

        player.finish = drain
        await self.marker("start")
        await self.sentence(1)
        self.client._on_binary(tone_packets(1)[0])
        await self.marker("sentence_end", sentence_id=1)
        await self.tts("stop")
        await asyncio.wait_for(self.client._meter.wait_idle(), 1)
        self.assertGreater(self.adapter.snapshot().mouth_level, 0)
        self.assertEqual(self.played(), [])
        release.set()
        await asyncio.wait_for(self.client._finish_task, 1)
        self.assertEqual(self.adapter.snapshot().mouth_level, 0)
        self.assertEqual(len(self.played()), 1)

    async def test_failed_output_never_confirms(self) -> None:
        with patch("net.client.playback_command", return_value=[sys.executable, "-c",
                   "import sys; sys.stdin.buffer.read(); sys.exit(1)"]):
            await self.start(playback="alsa")
        await self.marker("start")
        await self.sentence(1)
        self.client._on_binary(tone_packets(1)[0])
        await self.marker("sentence_end", sentence_id=1)
        await self.tts("stop")
        await asyncio.wait_for(self.client._finish_task, 2)
        self.assertEqual(self.played(), [])
        self.assertIs(self.rec.state, S.IDLE)
        self.assertEqual(self.adapter.snapshot().mouth_level, 0)

    async def test_abort_during_device_buffer(self) -> None:
        with patch("net.client.playback_command", return_value=["cat"]):
            await self.start(playback="alsa")
        await self.marker("start")
        await self.sentence(1)
        self.client._on_binary(tone_packets(1)[0])
        await self.marker("sentence_end", sentence_id=1)
        await wait_for(lambda: self.client._player.frames == 1)
        self.adapter.set_direction.assert_not_called()
        await self.tts("stop")
        await self.client.abort()
        self.assertEqual(self.played(), [])
        self.assertIs(self.rec.state, S.IDLE)
        self.assertGreater(self.client._quiet_until, asyncio.get_running_loop().time())
        self.assertIsNotNone(self.client.stats.abort_to_exit_ms)

    async def test_controller_receives_playback_without_socket(self) -> None:
        from protocol import Direction, ServerHello, decode, encode
        from server.core.dialog_controller import DialogController
        from server.providers.mock import MockAsr, MockLlm, MockTts
        from server.services.providers import Providers
        from server.tests.helpers import SID, settings, speech_packets

        cfg = ClientConfig("ws://localhost", TOKEN, "test", "test",
                           playback="pipewire", playback_metrics=True)
        client = VasyaClient(cfg, FaceEventDispatcher(FaceAdapter(), initial=S.CONNECTING))
        ws = AsyncMock()
        ws.recv.return_value = encode(ServerHello(SID))
        hello = await client._handshake(ws)
        request = decode(ws.send.await_args.args[0], Direction.CLIENT_TO_SERVER)
        with patch("net.client.playback_command", return_value=["cat"]):
            client._start_session(ws, hello)
        self.addAsyncCleanup(client._end_session)

        async def audio(data: bytes) -> None:
            client._on_binary(data)

        providers = Providers(MockAsr(), MockLlm(), MockTts(seconds=0.06))
        server = DialogController(SID, request, providers, settings(), client._on_text, audio)
        self.addAsyncCleanup(server.close)

        async def send(frame: str | bytes) -> None:
            if isinstance(frame, bytes):
                server.handle_audio(frame)
            else:
                await server.handle_text(frame)

        ws.send.side_effect = send
        with self.assertLogs("net.playback", level="INFO") as logs:
            await client.listen_start()
            for packet in speech_packets(10):
                await client.send_audio(packet)
            await client.listen_stop()
            await asyncio.wait_for(server.wait_idle(), 2)
            await asyncio.wait_for(client._finish_task, 2)
            await wait_for(lambda: server.stats["played"] == 2)
            self.assertEqual(len(server._turns()), 1)
        self.assertIn("request_id=1 outcome=completed", logs.output[0])
        self.assertIn("dropped=0", logs.output[0])
        self.assertNotIn(TOKEN, logs.output[0])
        self.assertIs(client.state, S.IDLE)
        self.assertIsNone(client._report)

    async def test_corrupt_audio_prevents_ack(self) -> None:
        with patch("net.client.playback_command", return_value=["cat"]):
            await self.start(playback="pipewire")
        await self.marker("start")
        await self.sentence(1)
        self.client._on_binary(bytes(4001))
        self.client._on_binary(tone_packets(1)[0])
        await self.marker("sentence_end", sentence_id=1)
        await self.tts("stop")
        await asyncio.wait_for(self.client._finish_task, 2)
        self.assertEqual(self.played(), [])

    async def test_two_sentences_wait_for_audio_and_keep_attention(self) -> None:
        await self.start()
        packets = tone_packets(3)
        await self.sentence(1)
        self.client._on_binary(packets[0])
        self.client._on_binary(packets[1])
        await self.sentence(2)
        self.client._on_binary(packets[2])
        await self.tts("stop")
        await self.client._on_text(json.dumps({"session_id": "s", "type": "custom", "payload": {
            "namespace": "jarvis", "event": "attention", "state": "listening"}}))
        self.adapter.set_direction.assert_not_called()
        self.assertIs(self.rec.state, S.SPEAKING)
        await asyncio.wait_for(self.client._finish_task, 2)
        self.assertEqual([a.args[0]["id"] for a in self.adapter.set_direction.call_args_list], [1, 2])
        active = [a.args for a in self.adapter.set_articulation.call_args_list if a.args[0] > 0]
        self.assertEqual(len(active), 3)
        self.assertTrue(all(shape for _, shape in active))
        self.assertIs(self.rec.state, S.LISTENING)
        self.assertIsNone(self.adapter.snapshot().viseme)

    async def test_abort_pending_stop_rejects_late_audio_and_direction(self) -> None:
        await self.start()
        await self.sentence(1)
        packet = tone_packets(1)[0]
        self.client._on_binary(packet)
        await self.tts("stop")
        self.assertTrue(await self.client.abort())
        await self.sentence(2)
        self.client._on_binary(packet)
        await self.tts("stop")
        self.assertIs(self.rec.state, S.IDLE)
        self.assertIsNone(self.client._finish_task)
        self.assertIsNone(self.adapter.snapshot().caption)
        self.adapter.set_direction.assert_not_called()
        self.assertEqual(self.client.stats.dropped_audio, 1)
        await self.tts("start")
        await self.sentence(3)
        self.client._on_binary(packet)
        await self.tts("stop")
        await asyncio.wait_for(self.client._finish_task, 2)
        self.adapter.set_direction.assert_called_once()
        self.assertEqual(self.adapter.set_direction.call_args.args[0]["id"], 3)

    async def test_server_interrupt_cancels_player_before_next_turn(self) -> None:
        await self.start()
        player = self.client._player = self.client._meter._player = Mock()
        player.close = AsyncMock()
        player.wait_idle = AsyncMock()
        entered, release = asyncio.Event(), asyncio.Event()

        async def flush() -> None:
            entered.set()
            await release.wait()

        player.flush = AsyncMock(side_effect=flush)
        await self.sentence(1)
        packet = tone_packets(1)[0]
        self.client._on_binary(packet)
        old_callback = player.feed.call_args.args[1]
        stop = asyncio.create_task(self.tts("stop", interrupted=True))
        try:
            await asyncio.wait_for(entered.wait(), 1)
            self.assertFalse(stop.done())
            old_callback()  # drain завершился во время отмены
        finally:
            release.set()
            await asyncio.wait_for(stop, 1)
        player.flush.assert_awaited_once()
        self.assertIs(self.rec.state, S.IDLE)
        self.assertIsNotNone(self.adapter.snapshot().interrupted_at)
        self.assertIsNone(self.adapter.snapshot().caption)
        self.assertIsNone(self.client._finish_task)
        await self.sentence(2)  # опоздавший пакет
        await self.tts("start")
        old_callback()  # такой же пакет после смены реплики
        await self.sentence(3)
        self.client._on_binary(packet)
        player.feed.call_args.args[1]()
        await self.tts("stop")
        await asyncio.wait_for(self.client._finish_task, 2)
        self.adapter.set_direction.assert_called_once()
        self.assertEqual(self.adapter.set_direction.call_args.args[0]["id"], 3)
        self.assertEqual(sum(a.args[0] > 0 for a in self.adapter.set_articulation.call_args_list), 1)

    async def test_visemes_only_interrupt_cancels_pending_stop(self) -> None:
        await self.start(animation=False)
        await self.sentence(1)
        self.client._on_binary(tone_packets(1)[0])
        await self.tts("stop")
        finish = self.client._finish_task
        await self.tts("stop", interrupted=True)
        await asyncio.gather(finish, return_exceptions=True)
        self.assertTrue(finish.cancelled())
        self.assertIs(self.rec.state, S.IDLE)
        self.assertIsNotNone(self.adapter.snapshot().interrupted_at)
        self.adapter.set_direction.assert_not_called()
        self.assertFalse(any(a.args[0] > 0 for a in self.adapter.set_articulation.call_args_list))

    async def test_new_start_discards_previous_tail_and_attention(self) -> None:
        await self.start()
        packet = tone_packets(1)[0]
        await self.sentence(1)
        self.client._on_binary(packet)
        await self.tts("stop")
        old_finish = self.client._finish_task
        await self.client._on_text(json.dumps({"session_id": "s", "type": "custom", "payload": {
            "namespace": "jarvis", "event": "attention", "state": "listening"}}))
        await self.tts("start")
        await self.sentence(2)
        self.assertEqual(self.adapter.snapshot().caption, "Фраза 2")
        self.client._on_binary(packet)
        await self.tts("stop")
        await asyncio.wait_for(self.client._finish_task, 2)
        self.assertTrue(old_finish.cancelled())
        self.assertIs(self.rec.state, S.IDLE)
        self.adapter.set_direction.assert_called_once()
        self.assertEqual(self.adapter.set_direction.call_args.args[0]["id"], 2)
        self.assertEqual(sum(a.args[0] > 0 for a in self.adapter.set_articulation.call_args_list), 1)

    async def test_invalid_gesture_keeps_audio(self) -> None:
        await self.start()
        await self.sentence(1, "run-command")
        self.client._on_binary(tone_packets(1)[0])
        await self.tts("stop")
        await asyncio.wait_for(self.client._finish_task, 2)
        self.adapter.set_direction.assert_called_once_with(None)
        self.assertEqual(self.client.stats.audio_in, 1)
        self.assertGreater(self.adapter.set_articulation.call_args_list[0].args[0], 0)

    async def test_disabled_features_use_legacy_level(self) -> None:
        await self.start(animation=False, visemes=False)
        await self.sentence(1)
        self.client._on_binary(tone_packets(1)[0])
        await wait_for(lambda: self.adapter.snapshot().mouth_level > 0)
        await self.tts("stop")
        self.adapter.set_direction.assert_not_called()
        self.adapter.set_articulation.assert_not_called()
        self.assertIs(self.rec.state, S.IDLE)

    async def test_stalled_player_cannot_hold_speaking(self) -> None:
        await self.start()
        player = self.client._player = self.client._meter._player = Mock()
        stalled = asyncio.Event()
        player.wait_idle = stalled.wait
        player.flush = AsyncMock()
        player.close = AsyncMock()
        await self.sentence(1)
        self.client._on_binary(tone_packets(1)[0])
        with patch("net.client.PLAYBACK_DRAIN_TIMEOUT_S", 0.02):
            await self.tts("stop")
            await asyncio.wait_for(self.client._finish_task, 1)
        self.assertIs(self.rec.state, S.IDLE)
        player.flush.assert_awaited_once()
        self.adapter.set_direction.assert_not_called()
        self.assertEqual(self.adapter.snapshot().mouth_level, 0)

    async def test_mute_offline(self) -> None:
        adapter = FaceAdapter()
        cfg = ClientConfig(url="ws://127.0.0.1:1/x", token=TOKEN, device_id="d", client_id="c",
                           capture="alsa", hands_free=True)
        client = VasyaClient(cfg, FaceEventDispatcher(adapter))
        self.assertEqual(await client.toggle_mute(), "muted")
        self.assertTrue(adapter.snapshot().muted)
        self.assertEqual(await client.toggle_mute(), "unmuted")
        self.assertFalse(adapter.snapshot().muted)


@LIVE
class NetClientTest(unittest.IsolatedAsyncioTestCase):
    def make(self, url: str, token: str = TOKEN, **kw) -> tuple["VasyaClient", Recorder]:
        cfg = ClientConfig(url=url, token=token, device_id="dev-test", client_id="cli-test",
                           hello_timeout_s=kw.pop("hello_timeout_s", 1.0),
                           backoff_initial_s=0.02, backoff_max_s=0.05)
        rec = Recorder()
        client = VasyaClient(cfg, rec, rng=lambda: 0.5, **kw)
        self.stop = asyncio.Event()
        self.task = asyncio.create_task(client.run(self.stop))
        self.addAsyncCleanup(self.finish)
        return client, rec

    async def finish(self) -> None:
        self.stop.set()
        await asyncio.wait_for(self.task, 5)

    async def test_handshake_and_reconnect_new_session(self) -> None:
        async def handler(conn: Conn, n: int) -> None:
            conn.client_hello = await conn.hello(f"sess-{n}")
            if n == 1:
                await asyncio.sleep(0.1)
                await conn.ws.close(1001, "restart")
            else:
                await hold(conn)

        async with MockServer(handler) as srv:
            client, rec = self.make(srv.url)
            await wait_for(lambda: client.session_id == "sess-2")
            c1 = srv.conns[0]
            self.assertEqual(c1.headers["Authorization"], f"Bearer {TOKEN}")
            self.assertEqual((c1.headers["Protocol-Version"], c1.headers["Device-Id"],
                              c1.headers["Client-Id"]), ("1", "dev-test", "cli-test"))
            self.assertNotIn(TOKEN, c1.path)
            self.assertEqual(c1.client_hello, {
                "type": "hello", "version": 1, "features": {"mcp": False, "aec": False},
                "transport": "websocket",
                "audio_params": {"format": "opus", "sample_rate": 16000, "channels": 1,
                                 "frame_duration": 60}})
            self.assertEqual(rec.states, [S.OFFLINE, S.CONNECTING, S.IDLE, S.OFFLINE,
                                          S.CONNECTING, S.IDLE])
            self.assertEqual(client.stats.sessions, 2)

    async def test_auth_rejected(self) -> None:
        async with MockServer(hold) as srv:
            with self.assertLogs("net.client", level="INFO") as logs:
                client, rec = self.make(srv.url, token="wrong-secret")
                await wait_for(lambda: client.stats.rejected >= 2)
            self.assertIs(rec.state, S.OFFLINE)
            self.assertEqual(client.stats.sessions, 0)
            text = "\n".join(logs.output)
            self.assertIn("HTTP 401", text)
            self.assertNotIn("wrong-secret", text)

    async def test_hello_failures(self) -> None:
        cases = {
            "timeout": None,
            "binary": b"\xf8\xff\xfe",
            "garbage": "{not json",
            "not hello": json.dumps({"type": "stt", "session_id": "x", "text": "a"}),
            "no session": json.dumps({"type": "hello", "transport": "websocket",
                                      "audio_params": {"format": "opus", "sample_rate": 24000,
                                                       "channels": 1, "frame_duration": 60}}),
            "bad rate": json.dumps({"type": "hello", "transport": "websocket", "session_id": "s",
                                    "audio_params": {"format": "opus", "sample_rate": 44100,
                                                     "channels": 1, "frame_duration": 60}}),
        }
        for name, reply in cases.items():
            with self.subTest(name):
                async def handler(conn: Conn, n: int, reply=reply) -> None:
                    await conn.next_json()
                    if reply is not None:
                        await conn.ws.send(reply)
                    await hold(conn)

                async with MockServer(handler) as srv:
                    client, rec = self.make(srv.url, hello_timeout_s=0.2)
                    await wait_for(lambda: len(srv.conns) >= 2)
                    self.assertEqual(client.stats.sessions, 0)
                    self.assertNotIn(S.IDLE, rec.states)
                    await self.finish()

    async def test_listen_cycle_uplink_order(self) -> None:
        done = asyncio.Event()

        async def handler(conn: Conn, n: int) -> None:
            await conn.hello("sess-1")
            conn.start = await conn.next_json()
            conn.stop = await conn.next_json()
            await conn.drain()
            done.set()
            await hold(conn)

        async with MockServer(handler) as srv:
            client, rec = self.make(srv.url)
            await wait_for(lambda: client.connected)
            self.assertEqual(await client.talk(0.6), "listen")
            await asyncio.wait_for(done.wait(), 5)
            c = srv.conns[0]
            self.assertEqual(c.start, {"session_id": "sess-1", "type": "listen", "state": "start",
                                       "mode": "manual"})
            self.assertEqual(c.stop, {"session_id": "sess-1", "type": "listen", "state": "stop"})
            self.assertEqual(len(c.audio), 10)          # 0,6 с / 60 мс
            self.assertEqual(c.audio_after_stop, 0)
            dec = opus.OpusDecoder(16000)
            self.assertTrue(all(len(dec.decode(p)) == 960 * 2 for p in c.audio))
            dec.close()
            self.assertEqual(rec.states[-2:], [S.LISTENING, S.THINKING])
            self.assertTrue(any(s is S.LISTENING and lv > 0.2 for s, lv in rec.levels))

    async def test_tts_cycle_face_follows_events(self) -> None:
        async def handler(conn: Conn, n: int) -> None:
            await conn.hello("sess-1")
            await conn.next_json()                      # listen start
            while (await conn.next_json())["type"] != "listen":
                pass                                    # до listen stop
            sid = "sess-1"
            await conn.send({"session_id": sid, "type": "stt", "text": "Вася, привет"})
            await conn.send({"session_id": sid, "type": "llm", "emotion": "sarcastic"})
            await conn.send({"session_id": sid, "type": "tts", "state": "start"})
            await conn.send({"session_id": sid, "type": "tts", "state": "sentence_start",
                             "text": "Ну привет."})
            for p in tone_packets(8):
                await conn.ws.send(p)
            await asyncio.sleep(0.6)
            await conn.send({"session_id": sid, "type": "tts", "state": "stop"})
            await hold(conn)

        async with MockServer(handler) as srv:
            client, rec = self.make(srv.url)
            await wait_for(lambda: client.connected)
            await client.talk(0.12)
            await wait_for(lambda: S.SPEAKING in rec.states)
            snap = rec.adapter.snapshot()
            self.assertEqual(snap.emotion, "sarcastic")
            await wait_for(lambda: rec.states[-1] is S.IDLE and client.stats.audio_in == 8)
            self.assertEqual(rec.states[-5:], [S.IDLE, S.LISTENING, S.THINKING, S.SPEAKING, S.IDLE])
            speaking = [lv for s, lv in rec.levels if s is S.SPEAKING]
            self.assertGreater(max(speaking), 0.5)      # рот двигался по настоящему звуку
            self.assertEqual(client.stats.dropped_audio, 0)

    async def test_garbage_unexpected_binary_foreign_sid_ignored(self) -> None:
        async def handler(conn: Conn, n: int) -> None:
            await conn.hello("sess-1")
            await conn.ws.send(tone_packets(1)[0])     # аудио до tts start
            await conn.ws.send("{oops")
            await conn.send({"session_id": "sess-1", "type": "notify", "url": "http://x"})
            await conn.send({"session_id": "other", "type": "stt", "text": "чужое"})
            await conn.send({"session_id": "sess-1", "type": "mcp",
                             "payload": {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}})
            await conn.send({"session_id": "sess-1", "type": "hello", "transport": "websocket",
                             "audio_params": {"format": "opus", "sample_rate": 24000,
                                              "channels": 1, "frame_duration": 60}})
            await conn.ws.send(b"\x00" * 5000)         # больше лимита
            await conn.send({"session_id": "sess-1", "type": "stt", "text": "своё"})
            await hold(conn)

        async with MockServer(handler) as srv:
            client, rec = self.make(srv.url)
            await wait_for(lambda: rec.caption == "своё")
            self.assertEqual(client.stats.dropped_audio, 2)
            self.assertEqual(client.stats.ignored_text, 5)
            self.assertEqual((client.stats.sessions, len(srv.conns)), (1, 1))
            self.assertIs(rec.state, S.IDLE)

    async def test_abort_while_speaking(self) -> None:
        got_abort = asyncio.Event()

        async def handler(conn: Conn, n: int) -> None:
            await conn.hello("sess-1")
            await conn.next_json()
            await conn.next_json()
            await conn.send({"session_id": "sess-1", "type": "tts", "state": "start"})
            for p in tone_packets(3):
                await conn.ws.send(p)
            msg = await conn.next_json()
            conn.abort = msg
            got_abort.set()
            for p in tone_packets(3):                   # сервер не успел остановиться
                await conn.ws.send(p)
            await conn.send({"session_id": "sess-1", "type": "tts", "state": "stop"})
            await hold(conn)

        async with MockServer(handler) as srv:
            client, rec = self.make(srv.url)
            await wait_for(lambda: client.connected)
            await client.talk(0.06)
            await wait_for(lambda: client.stats.audio_in == 3)
            self.assertEqual(await client.talk(), "abort")
            await asyncio.wait_for(got_abort.wait(), 3)
            self.assertEqual(srv.conns[0].abort, {"session_id": "sess-1", "type": "abort"})
            await wait_for(lambda: client.stats.dropped_audio == 3)
            self.assertIs(rec.state, S.IDLE)
            self.assertEqual(rec.levels[-1][1], 0.0)    # рот закрыт

    async def test_disconnect_during_listening_no_replay(self) -> None:
        async def handler(conn: Conn, n: int) -> None:
            await conn.hello(f"sess-{n}")
            if n == 1:
                await conn.next_json()                  # listen start
                frames = 0
                while frames < 3:
                    frames += isinstance(await conn.ws.recv(), bytes)
                await conn.ws.close(1011, "server crash")
            else:
                await conn.drain(1.0)                   # всё, что клиент пришлёт после переподключения
                await hold(conn)

        async with MockServer(handler) as srv:
            client, rec = self.make(srv.url)
            await wait_for(lambda: client.connected)
            await client.talk(3.0)
            await wait_for(lambda: client.session_id == "sess-2")
            self.assertIn(S.OFFLINE, rec.states[rec.states.index(S.LISTENING):])
            await asyncio.sleep(1.2)
            c2 = srv.conns[1]
            self.assertEqual([m["type"] for m in c2.received], ["hello"])
            self.assertEqual(c2.audio, [])               # фраза не продолжилась на новой сессии
            self.assertIs(rec.state, S.IDLE)

    async def test_disconnect_during_speaking(self) -> None:
        async def handler(conn: Conn, n: int) -> None:
            await conn.hello(f"sess-{n}")
            if n == 1:
                await conn.next_json()
                await conn.next_json()
                await conn.send({"session_id": "sess-1", "type": "tts", "state": "start"})
                await conn.send({"session_id": "sess-1", "type": "tts",
                                 "state": "sentence_start", "text": "Длинная фраза"})
                for p in tone_packets(2):
                    await conn.ws.send(p)
                await conn.ws.close(1001)
            else:
                await hold(conn)

        async with MockServer(handler) as srv:
            client, rec = self.make(srv.url)
            await wait_for(lambda: client.connected)
            await client.talk(0.06)
            await wait_for(lambda: client.session_id == "sess-2")
            i = rec.states.index(S.SPEAKING)
            self.assertEqual(rec.states[i:i + 4], [S.SPEAKING, S.OFFLINE, S.CONNECTING, S.IDLE])
            self.assertNotEqual(rec.caption, "Длинная фраза")   # субтитры сброшены при обрыве

    async def test_command_offline_is_dropped(self) -> None:
        async with MockServer(hold) as srv:
            client, rec = self.make(srv.url, token="wrong")
            await wait_for(lambda: client.stats.rejected >= 1)
            self.assertEqual(await client.talk(), "offline")
            self.assertEqual(srv.conns, [])

    async def test_replaced_uses_max_backoff(self) -> None:
        async def handler(conn: Conn, n: int) -> None:
            await conn.hello(f"sess-{n}")
            if n == 1:
                await conn.ws.close(4002, "replaced")
            else:
                await hold(conn)

        async with MockServer(handler) as srv:
            with self.assertLogs("net.client", level="INFO") as logs:
                client, _ = self.make(srv.url)
                await wait_for(lambda: client.session_id == "sess-2")
            self.assertTrue(any("4002" in line for line in logs.output))
            self.assertTrue(any("через 0.1 с" in line or "через 0.0 с" in line for line in logs.output))


@LIVE
class PureTest(unittest.TestCase):
    def test_echo_tail_requires_consecutive_quiet_frames(self) -> None:
        silence = bytes(1920)
        loud = b"\x00\x20" * 960
        for adaptive, barge_in in ((True, False), (False, False), (False, True)):
            cfg = ClientConfig("ws://localhost", TOKEN, "test", "test",
                               adaptive_echo_tail=adaptive, barge_in=barge_in)
            client = VasyaClient(cfg, Recorder())
            client._start_echo_tail()
            for frame in (silence, loud, silence, silence):
                self.assertEqual(client._block_echo(frame), not barge_in)
            self.assertEqual(client._block_echo(loud), not (adaptive or barge_in))
            client._quiet_until = 0
            self.assertFalse(client._block_echo(loud))

    def test_backoff(self) -> None:
        self.assertEqual(backoff_delay(0, 1, 30, lambda: 0.0), 0.5)
        self.assertEqual(backoff_delay(3, 1, 30, lambda: 1.0), 8.0)
        self.assertEqual(backoff_delay(10, 1, 30, lambda: 1.0), 30.0)
        self.assertEqual(backoff_delay(10_000, 1, 30, lambda: 0.0), 15.0)
        for a in range(12):
            self.assertLessEqual(backoff_delay(a, 1, 30), 30.0)

    def test_limited_log(self) -> None:
        t = [0.0]
        logger = logging.getLogger("test.limited")
        lim = LimitedLog(logger, limit=2, window_s=10, clock=lambda: t[0])
        with self.assertLogs(logger, "WARNING") as logs:
            for _ in range(5):
                lim.warning("k", "msg")
            t[0] = 11
            lim.warning("k", "msg")
        self.assertEqual(sum("msg" == r.getMessage() for r in logs.records), 3)
        self.assertTrue(any("подавлено" in r.getMessage() for r in logs.records))

    def test_config(self) -> None:
        base = dict(token="t", device_id="d", client_id="c")
        for bad in ("http://h/x", "ws://h/x?token=t", "ws://u:p@h/x", "ws:///x"):
            with self.subTest(bad), self.assertRaises(ConfigError):
                ClientConfig(url=bad, **base)
        self.assertTrue(ClientConfig(url="ws://10.0.0.5:8000/x", **base).insecure)
        self.assertFalse(ClientConfig(url="ws://127.0.0.1:8000/x", **base).insecure)
        self.assertFalse(ClientConfig(url="wss://srv/x", **base).insecure)
        with self.assertRaises(ConfigError):
            ClientConfig(url="ws://h/x", token="", device_id="d", client_id="c")
        with self.assertRaises(ConfigError):
            ClientConfig(url="ws://h/x", token="t", device_id="bad id", client_id="c")
        self.assertNotIn("supersecret", repr(ClientConfig(url="ws://h/x", token="supersecret",
                                                          device_id="d", client_id="c")))
        with tempfile.NamedTemporaryFile("w", suffix=".token") as fh:
            fh.write("from-file\n")
            fh.flush()
            cfg = ClientConfig.from_env({"VASYA_SERVER_URL": "ws://h/x",
                                         "VASYA_DEVICE_TOKEN_FILE": fh.name,
                                         "VASYA_DEVICE_ID": "box-1"})
        self.assertEqual((cfg.token, cfg.device_id, cfg.client_id), ("from-file", "box-1",
                                                                     "box-1-face"))
        with self.assertRaises(ConfigError):
            ClientConfig.from_env({"VASYA_DEVICE_TOKEN": "t"})

    def test_levels(self) -> None:
        self.assertEqual(pcm_level(bytes(1920)), 0.0)
        loud = array("h", [20000, -20000] * 480).tobytes()
        self.assertEqual(pcm_level(loud), 1.0)
        up = TestUplink(60)
        frames = list(up.frames(0.3))
        up.close()
        self.assertEqual(len(frames), 5)
        self.assertTrue(all(0 < len(p) <= 4000 and 0 <= lv <= 1 for p, lv in frames))


def _have_server() -> bool:
    try:
        import fastapi  # noqa: F401
        import uvicorn  # noqa: F401
    except ImportError:
        return False
    return True


@unittest.skipUnless(HAVE_WS and HAVE_OPUS and _have_server(),
                     "e2e с FastAPI — только где стоит сервер (ПК)")
class ServerE2ETest(unittest.IsolatedAsyncioTestCase):
    """Клиент приставки против настоящего server/ (mock-провайдеры): кнопка → сервер → лицо."""

    async def test_full_cycle_with_fastapi(self) -> None:
        import uvicorn
        if str(PROTOCOL_ROOT) not in sys.path:
            sys.path.append(str(PROTOCOL_ROOT))
        from server.api.main import WS_PATH, create_app
        from server.core.config import Settings

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        app = create_app(Settings(auth_token=TOKEN))
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", ws_max_size=65536))
        srv_task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            while not server.started:
                await asyncio.sleep(0.01)
            cfg = ClientConfig(url=f"ws://127.0.0.1:{port}{WS_PATH}", token=TOKEN,
                               device_id="e2e-box", client_id="e2e-face")
            rec = Recorder()
            client = VasyaClient(cfg, rec)
            stop = asyncio.Event()
            task = asyncio.create_task(client.run(stop))
            await wait_for(lambda: client.connected)
            self.assertEqual(await client.talk(0.6), "listen")
            await wait_for(lambda: S.SPEAKING in rec.states, 5)
            self.assertEqual(rec.adapter.snapshot().emotion, "happy")
            await wait_for(lambda: rec.states[-1] is S.IDLE, 10)
            self.assertEqual(rec.states, [S.OFFLINE, S.CONNECTING, S.IDLE, S.LISTENING,
                                          S.THINKING, S.SPEAKING, S.IDLE])
            self.assertEqual(client.stats.audio_out, 10)
            self.assertEqual(client.stats.audio_in, 60)
            self.assertEqual((client.stats.dropped_audio, client.stats.ignored_text), (0, 0))
            self.assertGreater(max(lv for s, lv in rec.levels if s is S.SPEAKING), 0.3)
            stop.set()
            await asyncio.wait_for(task, 5)
            self.assertIs(rec.state, S.OFFLINE)
        finally:
            server.should_exit = True
            await srv_task
            sock.close()



# --- MCP устройства (этап server/06) -----------------------------------------------------------

class DeviceToolsTest(unittest.TestCase):
    def setUp(self) -> None:
        from net.device_tools import DeviceSettings, build_device_mcp
        from statusbar.model import NetKind, StatusModel
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.adapter = FaceAdapter()
        self.status = StatusModel()
        self.status.update_system(net=NetKind.ETHERNET, temp_c=47.25)
        self.settings_cls = DeviceSettings
        self.mcp = build_device_mcp(self.adapter, DeviceSettings(Path(self.tmp.name)),
                                    state=lambda: "IDLE", status=self.status)

    def call(self, name: str, args: dict, rid: int = 1) -> dict:
        return self.mcp.handle({"jsonrpc": "2.0", "id": rid, "method": "tools/call",
                                "params": {"name": name, "arguments": args}})

    def test_list_and_status(self) -> None:
        tools = self.mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list",
                                 "params": {"cursor": ""}})["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["self.get_device_status",
                                                      "self.audio_speaker.set_volume",
                                                      "self.screen.set_brightness"])
        status = json.loads(self.call("self.get_device_status", {})["result"]["content"][0]["text"])
        self.assertEqual(status, {"volume": 70, "brightness": 100, "assistant_state": "IDLE",
                                  "audio_output": False, "network": "ethernet",
                                  "temperature_c": 47.2, "server_rtt_ms": None})

    def test_set_and_persist(self) -> None:
        self.assertEqual(self.call("self.screen.set_brightness", {"brightness": 30})["result"]
                         ["content"][0]["text"], "true")
        self.call("self.audio_speaker.set_volume", {"volume": 15})
        snap = self.adapter.snapshot()
        self.assertEqual((snap.brightness, snap.caption), (30, "Яркость: 30"))
        again = self.settings_cls(Path(self.tmp.name))
        self.assertEqual((again.get("volume"), again.get("brightness")), (15, 30))
        (Path(self.tmp.name) / "device-settings.json").write_text('{"volume": 999, "brightness": "x"}')
        broken = self.settings_cls(Path(self.tmp.name))
        self.assertEqual((broken.get("volume"), broken.get("brightness")), (70, 100))

    def test_rejected(self) -> None:
        for name, args in (("self.audio_speaker.set_volume", {"volume": 101}),
                           ("self.audio_speaker.set_volume", {"volume": "5"}),
                           ("self.screen.set_brightness", {}),
                           ("self.reboot", {}), ("shell", {"cmd": "id"})):
            with self.subTest(name=name, args=args):
                self.assertEqual(self.call(name, args)["error"]["code"], -32602)

    def test_dim(self) -> None:
        import pygame
        from face.runner import FaceRunner
        surf = pygame.Surface((4, 4))
        surf.fill((200, 200, 200))
        FaceRunner._dim(surf, 100)
        self.assertEqual(surf.get_at((0, 0))[:3], (200, 200, 200))
        FaceRunner._dim(surf, 50)
        self.assertEqual(surf.get_at((0, 0))[0], 200 * 128 // 255)
        surf.fill((200, 200, 200))
        FaceRunner._dim(surf, 0)                       # не темнее 10 %
        self.assertGreater(surf.get_at((0, 0))[0], 15)

    # При сравнении яркости фаза пульсации антенны должна совпадать.
    @patch("face.robot.time", Mock(monotonic=Mock(return_value=1.0)))
    def test_face_predimmed(self) -> None:
        import pygame
        from face.robot import RobotFace
        screen = pygame.Surface((320, 180))
        face = RobotFace(screen)
        face.draw()
        bright = sum(screen.get_at((160, y))[2] for y in range(0, 180, 4))
        face.set_brightness(40)
        face.draw()
        dim = sum(screen.get_at((160, y))[2] for y in range(0, 180, 4))
        self.assertLess(dim, bright * 0.5)
        face.set_brightness(100)
        face.draw()
        self.assertEqual(sum(screen.get_at((160, y))[2] for y in range(0, 180, 4)), bright)


@LIVE
class NetClientMcpTest(unittest.IsolatedAsyncioTestCase):
    async def test_mcp_over_websocket(self) -> None:
        from net.device_tools import DeviceSettings, build_device_mcp

        async def handler(conn: Conn, n: int) -> None:
            conn.client_hello = await conn.hello("sess-1")
            for i, (method, params) in enumerate((
                    ("initialize", {"capabilities": {}}),
                    ("tools/list", {"cursor": "", "withUserTools": False}),
                    ("tools/call", {"name": "self.screen.set_brightness",
                                    "arguments": {"brightness": 25}}),
                    ("tools/call", {"name": "self.reboot", "arguments": {}})), start=1):
                await conn.send({"session_id": "sess-1", "type": "mcp",
                                 "payload": {"jsonrpc": "2.0", "id": i, "method": method,
                                             "params": params}})
                await conn.next_json()
            # пачка запросов сверх лимита частоты — лишние отбрасываются
            for i in range(40):
                await conn.send({"session_id": "sess-1", "type": "mcp",
                                 "payload": {"jsonrpc": "2.0", "id": 100 + i,
                                             "method": "tools/list"}})
            await conn.drain(0.5)
            await hold(conn)

        adapter = FaceAdapter()
        rec = Recorder()
        rec.adapter = adapter
        mcp = build_device_mcp(adapter, DeviceSettings(None))
        async with MockServer(handler) as srv:
            cfg = ClientConfig(url=srv.url, token=TOKEN, device_id="d", client_id="c")
            client = VasyaClient(cfg, rec, mcp=mcp)
            stop = asyncio.Event()
            task = asyncio.create_task(client.run(stop))
            try:
                await wait_for(lambda: bool(srv.conns) and len(srv.conns[0].received) >= 1 + 4 + 10,
                               5)
                await asyncio.sleep(0.6)
                c = srv.conns[0]
                self.assertEqual(c.client_hello["features"], {"mcp": True, "aec": False})
                replies = [m for m in c.received if m["type"] == "mcp"]
                self.assertTrue(all(m["session_id"] == "sess-1" for m in replies))
                self.assertEqual(replies[1]["payload"]["result"]["tools"][2]["name"],
                                 "self.screen.set_brightness")
                self.assertEqual(replies[2]["payload"]["result"]["isError"], False)
                self.assertEqual(replies[3]["payload"]["error"]["code"], -32602)
                self.assertEqual(adapter.snapshot().brightness, 25)
                burst = len(replies) - 4
                self.assertLess(burst, 40)
                self.assertGreaterEqual(burst, 10)
            finally:
                stop.set()
                await asyncio.wait_for(task, 5)


@unittest.skipUnless(HAVE_WS and HAVE_OPUS and _have_server(),
                     "e2e с FastAPI — только где стоит сервер (ПК)")
class ServerToolsE2ETest(unittest.IsolatedAsyncioTestCase):
    """Голосовая просьба (mock ASR) -> mock LLM просит инструмент -> MCP приставки -> лицо."""

    async def test_volume_and_brightness_via_server(self) -> None:
        import uvicorn
        if str(PROTOCOL_ROOT) not in sys.path:
            sys.path.append(str(PROTOCOL_ROOT))
        from net.device_tools import DeviceSettings, build_device_mcp
        from server.api.main import WS_PATH, create_app
        from server.core.config import Settings

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        app = create_app(Settings(auth_token=TOKEN, tts_realtime=False,
                                  mock_asr_texts="Вася, сделай потише|Вася, сделай темнее"))
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", ws_max_size=65536))
        srv_task = asyncio.create_task(server.serve(sockets=[sock]))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        try:
            while not server.started:
                await asyncio.sleep(0.01)
            rec = Recorder()
            settings = DeviceSettings(Path(tmp.name))
            mcp = build_device_mcp(rec.adapter, settings, state=lambda: rec.state.value)
            cfg = ClientConfig(url=f"ws://127.0.0.1:{port}{WS_PATH}", token=TOKEN,
                               device_id="e2e-box", client_id="e2e-face")
            client = VasyaClient(cfg, rec, mcp=mcp)
            stop = asyncio.Event()
            task = asyncio.create_task(client.run(stop))
            await wait_for(lambda: client.connected and client.stats.mcp_requests >= 2)
            for _ in range(2):
                n = len(rec.states)
                await client.talk(0.3)
                await wait_for(lambda: rec.states[n:].count(S.IDLE) >= 1, 10)
            self.assertEqual((settings.get("volume"), settings.get("brightness")), (40, 40))
            self.assertEqual(rec.adapter.snapshot().brightness, 40)
            self.assertEqual(client.stats.mcp_requests, 4)    # initialize, tools/list, 2×call
            audit = app.state.vasya.tools.audit
            self.assertEqual([(e.tool, e.status) for e in audit],
                             [("device_audio_speaker_set_volume", "ok"),
                              ("device_screen_set_brightness", "ok")])
            stop.set()
            await asyncio.wait_for(task, 5)
        finally:
            server.should_exit = True
            await srv_task
            sock.close()


if __name__ == "__main__":
    unittest.main()
