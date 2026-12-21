"""Режим без кнопки на клиенте (server/04 + client/02): непрерывный микрофон, подсказки лицу, mute.

Микрофон — заглушка (python пишет кадры тона в реальном темпе), сервер — mock на websockets.
"""

from __future__ import annotations

import asyncio
import json
import sys
import unittest

from test_net_client import (LIVE, TOKEN, Conn, MockServer, Recorder, S, hold, tone_packets,  # noqa: E402
                             wait_for)

try:
    from net import audio_io, client as client_mod
    from net.client import VasyaClient
    from net.config import ClientConfig, ConfigError
except ImportError:      # нет websockets/libopus — тесты ниже пропускаются (LIVE)
    pass

FAKE_MIC = [sys.executable, "-c", (
    "import sys, time, math, struct\n"
    "t = time.monotonic()\n"
    "frame = b''.join(struct.pack('<h', int(8000 * math.sin(i / 6))) for i in range(960))\n"
    "while True:\n"
    "    sys.stdout.buffer.write(frame); sys.stdout.buffer.flush()\n"
    "    t += 0.06; time.sleep(max(0, t - time.monotonic()))\n")]


async def pump(conn: "Conn", seconds: float) -> None:
    """Читать кадры клиента ровно seconds секунд (звук идёт непрерывно — «до тишины» не дождаться)."""
    try:
        async with asyncio.timeout(seconds):
            while True:
                await conn.next_json(seconds + 1)
    except (TimeoutError, asyncio.TimeoutError):
        pass


def attention(sid: str, state: str) -> dict:
    return {"session_id": sid, "type": "custom",
            "payload": {"namespace": "jarvis", "event": "attention", "state": state}}


@LIVE
class HandsFreeClientTest(unittest.IsolatedAsyncioTestCase):
    async def test_preview_session_and_strict_boolean(self):
        states = []
        cfg = ClientConfig(url="ws://127.0.0.1:1/x", token=TOKEN, device_id="d", client_id="c")
        client = VasyaClient(cfg, Recorder(), camera_preview=states.append)
        client.session_id = "s"
        for sid, value in (("other", True), ("s", 1), ("s", "false"), ("s", True),
                           ("s", False), ("s", True)):
            await client._on_text(json.dumps({"session_id": sid, "type": "custom", "payload": {
                "namespace": "jarvis", "event": "camera_preview", "visible": value}}))
        await client._end_session()
        self.assertEqual(states, [True, False, True, False])

    async def test_status_is_session_bound_and_does_not_drive_face(self) -> None:
        from statusbar import StatusModel
        status = StatusModel()
        cfg = ClientConfig(url="ws://127.0.0.1:1/x", token=TOKEN, device_id="d", client_id="c",
                           capture="alsa", hands_free=True)
        client = VasyaClient(cfg, Recorder(), status=status)
        client.session_id = "s"
        initial = client.state

        async def event(code, sid="s"):
            await client._on_text(json.dumps({"session_id": sid, "type": "custom", "payload": {
                "namespace": "jarvis", "event": "speech_status", "state": code}}))

        await event("hearing")
        await event("other_voice", "another")
        self.assertEqual(status.snapshot()[0].speech, "hearing")
        self.assertIs(client.state, initial)
        await event("recognizing")
        await client._on_text(json.dumps({"session_id": "s", "type": "stt", "text": "Вася"}))
        self.assertEqual(status.snapshot()[0].speech, "")
        await event("no_wake")
        await client._end_session()
        self.assertEqual(status.snapshot()[0].speech, "")

    def setUp(self) -> None:
        self._cmd = client_mod.capture_command
        client_mod.capture_command = lambda spec, rate: FAKE_MIC
        self._tail = client_mod.ECHO_TAIL_S
        client_mod.ECHO_TAIL_S = 0.15
        self.addCleanup(self.restore)

    def restore(self) -> None:
        client_mod.capture_command = self._cmd
        client_mod.ECHO_TAIL_S = self._tail

    def make(self, url: str, **cfg) -> tuple["VasyaClient", Recorder]:
        config = ClientConfig(url=url, token=TOKEN, device_id="dev-test", client_id="cli-test",
                              hello_timeout_s=1.0, backoff_initial_s=0.02, backoff_max_s=0.05,
                              capture="alsa", hands_free=True, **cfg)
        rec = Recorder()
        client = VasyaClient(config, rec, rng=lambda: 0.5)
        self.stop = asyncio.Event()
        self.task = asyncio.create_task(client.run(self.stop))
        self.addAsyncCleanup(self.finish)
        return client, rec

    async def finish(self) -> None:
        self.stop.set()
        await asyncio.wait_for(self.task, 5)

    async def dialog(self, conn: Conn, sid: str) -> dict:
        """Сценарий сервера: принял фразу -> думает -> говорит 0,5 с -> окно диалога -> idle."""
        marks = {}
        await conn.hello(sid)
        marks["listen"] = await conn.next_json()
        await pump(conn, 0.4)
        marks["idle_audio"] = len(conn.audio)
        await conn.send(attention(sid, "thinking"))
        await conn.send({"session_id": sid, "type": "stt", "text": "вася привет"})
        await conn.send({"session_id": sid, "type": "tts", "state": "start"})
        await pump(conn, 0.15)                          # кадры, уже бывшие в пути
        conn.audio.clear()
        for packet in tone_packets(6):
            await conn.ws.send(packet)
            await pump(conn, 0.06)
        marks["speaking_audio"] = len(conn.audio)
        await conn.send({"session_id": sid, "type": "tts", "state": "stop"})
        await conn.send(attention(sid, "listening"))
        await pump(conn, 0.6)
        marks["after_audio"] = len(conn.audio)
        await conn.send(attention(sid, "idle"))
        return marks

    async def test_stream_gated_while_speaking(self) -> None:
        result = {}

        async def handler(conn: Conn, n: int) -> None:
            result.update(await self.dialog(conn, "sess-1"))
            await hold(conn)

        async with MockServer(handler) as srv:
            client, rec = self.make(srv.url)
            await wait_for(lambda: "after_audio" in result and rec.state is S.IDLE
                           and rec.states[-2:] == [S.LISTENING, S.IDLE], 6)
            self.assertEqual(result["listen"], {"session_id": "sess-1", "type": "listen",
                                                "state": "start", "mode": "realtime"})
            self.assertGreaterEqual(result["idle_audio"], 4)          # микрофон шёл и в IDLE
            self.assertEqual(result["speaking_audio"], 0)             # во время ответа — тишина
            self.assertGreaterEqual(result["after_audio"], 4)         # после хвоста эха — снова идёт
            self.assertEqual(rec.states[rec.states.index(S.THINKING) - 1:],
                             [S.LISTENING, S.THINKING, S.SPEAKING, S.IDLE, S.LISTENING, S.IDLE])

    async def test_barge_in_keeps_streaming(self) -> None:
        result = {}

        async def handler(conn: Conn, n: int) -> None:
            result.update(await self.dialog(conn, "sess-1"))
            await hold(conn)

        async with MockServer(handler) as srv:
            self.make(srv.url, barge_in=True)
            await wait_for(lambda: "after_audio" in result, 6)
            self.assertGreaterEqual(result["speaking_audio"], 4)      # микрофон слышен и во время ответа

    async def test_mute_and_button(self) -> None:
        seen: list[dict] = []
        got = asyncio.Event()

        async def handler(conn: Conn, n: int) -> None:
            await conn.hello("sess-1")
            try:
                while True:
                    seen.append(await conn.next_json(5))
                    got.set()
            except asyncio.TimeoutError:
                pass

        async with MockServer(handler) as srv:
            client, rec = self.make(srv.url)
            await wait_for(lambda: len(seen) == 1 and len(srv.conns[0].audio) > 2)
            self.assertEqual(await client.talk(), "attention")          # «кнопка»: слушай без «Вася»
            await wait_for(lambda: len(seen) == 2)
            self.assertEqual((seen[1]["state"], seen[1]["text"]), ("detect", "кнопка"))
            self.assertEqual(await client.toggle_mute(), "muted")
            await wait_for(lambda: len(seen) == 3)
            self.assertEqual(seen[2]["state"], "stop")
            await asyncio.sleep(0.15)
            n = len(srv.conns[0].audio)
            await asyncio.sleep(0.3)
            self.assertEqual(len(srv.conns[0].audio), n)                # звук на сервер не идёт
            self.assertEqual(await client.talk(), "ignored")
            self.assertEqual(await client.toggle_mute(), "unmuted")
            await wait_for(lambda: len(seen) == 4 and len(srv.conns[0].audio) > n + 2)
            self.assertEqual((seen[3]["state"], seen[3]["mode"]), ("start", "realtime"))

    def test_config(self) -> None:
        with self.assertRaises(ConfigError):
            ClientConfig(url="ws://127.0.0.1:1/x", token="t", device_id="d", client_id="c", hands_free=True)
        env = {"VASYA_SERVER_URL": "ws://127.0.0.1:1/x", "VASYA_DEVICE_TOKEN": "t",
               "VASYA_AUDIO_CAPTURE": "alsa", "VASYA_HANDS_FREE": "1", "VASYA_BARGE_IN": "no"}
        cfg = ClientConfig.from_env(env)
        self.assertEqual((cfg.hands_free, cfg.barge_in), (True, False))
        with self.assertRaises(ConfigError):
            ClientConfig.from_env({**env, "VASYA_HANDS_FREE": "может быть"})


if __name__ == "__main__":
    unittest.main()
