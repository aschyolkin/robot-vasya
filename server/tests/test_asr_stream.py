"""Локальный протокол TinyASR, ограничение очереди, проба и границы реплики."""

import asyncio
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from server.providers.tinyasr import TinyAsr, streaming_wav_header
from server.services.asr_stream import SpeechInput
from server.services.vad import AdaptiveVad, build_vad_factory


class IsolationTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("docker"), "нужен docker compose config")
    def test_isolated_compose(self) -> None:
        source = (Path(__file__).parents[1] / "deploy/compose.yaml").read_text()
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / "empty.env"
            env.touch()
            compose = Path(tmp) / "compose.yaml"
            compose.write_text(source.replace("@TAG@", "test").replace(
                "/mnt/data/apps/vasya/secrets/vasya.env", str(env)))
            result = subprocess.run(["docker", "compose", "-f", str(compose), "config", "--format", "json"],
                                    check=True, capture_output=True)
        config = json.loads(result.stdout)
        services = config["services"]
        asr = services["vasya-tinyasr"]
        self.assertEqual(set(asr["networks"]), {"speech"})
        self.assertTrue(config["networks"]["speech"]["internal"])
        self.assertFalse(any(asr.get(k) for k in ("ports", "volumes", "depends_on")))
        self.assertNotIn("shepni-asr", source)
        self.assertEqual(asr["image"], "shepni-tinyasr:525b2b7-v2")
        self.assertEqual(asr["pull_policy"], "never")
        self.assertTrue(asr["read_only"])
        self.assertEqual(float(asr["cpus"]), 2)
        self.assertEqual(int(asr["mem_limit"]), 2**30)
        self.assertEqual(asr["cpu_shares"], 256)
        self.assertIn("speech", services["api"]["networks"])
        self.assertEqual(services["api"]["environment"]["VASYA_ASR_URL"], "ws://vasya-tinyasr:37613/asr")

    @unittest.skipUnless(shutil.which("ffmpeg"), "нужен ffmpeg")
    def test_streaming_wav(self) -> None:
        pcm = b"\x1c\x00" * 16000
        output = subprocess.run(["ffmpeg", "-v", "error", "-probesize", "4096", "-analyzeduration", "1",
                                 "-i", "pipe:0", "-f", "s16le", "pipe:1"],
                                input=streaming_wav_header() + pcm, capture_output=True, check=True)
        self.assertEqual(output.stdout, pcm)


class LiveTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.asr = TinyAsr("ws://local/asr", mode="live", timeout_s=1)
        self.input = SpeechInput(self.asr)
        self.addCleanup(self.input.reset)
        self.connection = self.enterContext(patch("server.providers.tinyasr.connect")).return_value
        self.ws = self.connection.__aenter__.return_value
        self.events = asyncio.Queue()
        self.ws.recv.side_effect = self.events.get
        self.events.put_nowait('{"type":"ready"}')
        self.ended = asyncio.Event()
        self.sent = asyncio.Event()

        async def send(data):
            if data == '{"type":"end"}':
                self.ended.set()
            if isinstance(data, bytes) and not data.startswith(b"RIFF"):
                self.sent.set()

        self.ws.send.side_effect = send

    async def test_live_once(self) -> None:
        vad = Mock(speech=False)
        vad.accept.return_value = []
        self.input.accept(vad, b"aa")
        vad.speech = True
        self.input.accept(vad, b"bb")
        await asyncio.wait_for(self.sent.wait(), 1)
        self.events.put_nowait('{"type":"partial","text":"да","settling":true}')
        self.events.put_nowait('{"type":"partial","text":"нет","settling":false}')
        self.events.put_nowait('{"type":"final","text":"Вася","speechFinal":false}')
        vad.accept.return_value = [b"aabbcc"]
        utterance, = self.input.accept(vad, b"cc")
        await asyncio.wait_for(self.ended.wait(), 1)
        self.events.put_nowait('{"type":"final","text":"нет","speechFinal":true}')
        self.events.put_nowait('{"type":"done"}')
        self.assertEqual(await utterance.transcribe(), "Вася нет")
        with self.assertRaises(RuntimeError):
            await utterance.transcribe()
        header, *chunks, end = [call.args[0] for call in self.ws.send.await_args_list]
        self.assertEqual(json.loads(header)["mode"], "live")
        self.assertEqual(b"".join(chunks), streaming_wav_header() + b"aabbcc")
        self.assertEqual(json.loads(end), {"type": "end"})

    async def test_no_final_no_agreement(self) -> None:
        self.input.feed(b"aa")
        utterance = self.input.finish(b"aa")
        await asyncio.wait_for(self.ended.wait(), 1)
        self.events.put_nowait('{"type":"partial","text":"да"}')
        self.events.put_nowait('{"type":"done"}')
        self.assertEqual(await utterance.transcribe(), "")
        self.assertEqual(await self.input.finish(b"").transcribe(), "")

    async def test_timeout_after_ready_falls_back_once(self) -> None:
        self.asr.timeout_s = .1
        self.asr.transcribe = AsyncMock(return_value="повтор")
        self.input.feed(b"aa")
        await asyncio.wait_for(self.sent.wait(), 1)
        utterance = self.input.finish(b"aa")
        self.assertEqual(await asyncio.wait_for(utterance.transcribe(), 1), "повтор")
        self.asr.transcribe.assert_awaited_once_with(b"aa", 16000)

    async def test_negative_does_not_cancel_pending(self) -> None:
        detector = Mock()
        detector.accept.side_effect = [True, False]
        audio = SpeechInput(self.asr, detector=detector)
        vad = Mock(speech=True)
        vad.accept.side_effect = [[], [b"aabb"], [b"cc"]]
        audio.accept(vad, b"aa")
        utterance, = audio.accept(vad, b"bb")
        self.assertEqual(audio.accept(vad, b"cc"), [])
        await asyncio.wait_for(self.ended.wait(), 1)
        self.events.put_nowait('{"type":"final","text":"Вася"}')
        self.events.put_nowait('{"type":"done"}')
        self.assertEqual(await utterance.transcribe(), "Вася")

    async def test_overflow_falls_back_once(self) -> None:
        self.asr.transcribe = AsyncMock(return_value="заново")
        for _ in range(65):
            self.input.feed(b"ab")
        text = await self.input.finish(b"ab" * 65).transcribe()
        self.assertEqual(text, "заново")
        self.asr.transcribe.assert_awaited_once_with(b"ab" * 65, 16000)

    async def test_disconnected_before_done(self) -> None:
        self.asr.transcribe = AsyncMock(return_value="готово")
        self.input.feed(b"ab")
        self.events.put_nowait('{"type":"final","text":"да"}')
        self.events.put_nowait('{"type":"error"}')
        self.assertEqual(await self.input.finish(b"ab").transcribe(), "готово")
        self.asr.transcribe.assert_awaited_once()

    async def test_reset_cancels(self) -> None:
        closed = asyncio.Event()
        self.connection.__aexit__.side_effect = lambda *args: closed.set()
        self.input.feed(b"ab")
        await asyncio.wait_for(self.sent.wait(), 1)
        self.input.reset()
        await asyncio.wait_for(closed.wait(), 1)
        self.assertFalse(self.ended.is_set())

    async def test_busy_probe(self) -> None:
        self.assertTrue(await self.asr.ready())
        self.asr.timeout_s = 5
        self.asr._request = AsyncMock(side_effect=lambda audio: None)

        async def busy(audio):
            await asyncio.sleep(3.2)

        self.asr._request.side_effect = busy
        with patch("server.providers.tinyasr.PROBE_TIMEOUT_S", .01):
            self.assertTrue(await self.asr.ready())
            self.asr._last_success -= 11
            self.assertFalse(await self.asr.ready())
        self.asr._request.side_effect = [None, ConnectionError(), TimeoutError()]
        self.assertTrue(await self.asr.ready())
        self.assertFalse(await self.asr.ready())
        self.assertFalse(await self.asr.ready())

    async def test_detector_buffer_and_bypass(self) -> None:
        detector = Mock()
        detector.accept.side_effect = [False, False, False, True]
        audio = SpeechInput(self.asr, detector=detector, pre_roll_ms=20)
        vad = Mock(speech=True)
        vad.accept.side_effect = [[b"xx"], [], [], [], [b"vv"], [b"ww"]]
        self.assertEqual(audio.accept(vad, b"xx"), [])
        self.connection.__aenter__.assert_not_awaited()
        audio.observe(b"zz" * 500)
        audio.accept(vad, b"aa" * 320)
        audio.accept(vad, b"bb" * 160)
        audio.accept(vad, b"cc" * 160)
        utterance, = audio.accept(vad, b"dd", require_wake=False)
        await asyncio.wait_for(self.ended.wait(), 1)
        sent = [call.args[0] for call in self.ws.send.await_args_list]
        self.assertEqual(b"".join(sent[2:-1]), b"bb" * 160 + b"cc" * 160 + b"dd")
        utterance.cancel()
        self.assertEqual(len(audio.accept(vad, b"ww", require_wake=False)), 1)


class AdaptiveTest(unittest.TestCase):
    def test_hint_window(self) -> None:
        normal, early = Mock(), Mock(speech=False)
        normal.accept.side_effect = [[], [], [], [b"long"]]
        early.accept.side_effect = [[b"short"], [b"part1"], [b"part2"], []]
        vad = AdaptiveVad(normal, early)
        vad.endpoint_hint = True
        self.assertEqual(vad.accept(b"aa"), [b"short"])
        self.assertFalse(vad.endpoint_hint)
        self.assertEqual(vad.accept(b"bb"), [])
        vad.endpoint_hint = True
        self.assertEqual(vad.accept(b"cc"), [])
        self.assertEqual(vad.accept(b"dd"), [b"long"])

    def test_limits(self) -> None:
        for value in (199, 700, 701):
            with self.assertRaises(ValueError):
                build_vad_factory("", adaptive_ms=value)
