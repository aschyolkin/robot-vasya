"""Контракт закрытого WebSocket-сервиса TinyASR."""

import io
import json
import unittest
import wave
from unittest.mock import AsyncMock, patch

from server.providers.mock import build


class TinyAsrTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.asr = build("tinyasr", "mock", "mock", asr_url="ws://vasya-tinyasr:37613/asr").asr
        self.ws = AsyncMock()
        self.connect = self.enterContext(patch("server.providers.tinyasr.connect"))
        self.connect.return_value.__aenter__.return_value = self.ws

    async def test_recording(self) -> None:
        self.ws.recv.side_effect = ['{"type":"ready"}', json.dumps({
            "type": "done", "segments": [{"text": " Вася, "}, {"text": "который час?"}]})]
        pcm = b"\x01\x00" * 480000
        self.assertEqual(await self.asr.transcribe(pcm, 16000), "Вася, который час?")
        header, *chunks, end = [call.args[0] for call in self.ws.send.await_args_list]
        self.assertEqual(json.loads(header), {"engine": "tinyasr", "mode": "recording",
                                             "language": "ru", "mime": "audio/wav"})
        self.assertEqual(json.loads(end), {"type": "end"})
        self.assertTrue(all(len(chunk) <= 1024 * 1024 for chunk in chunks))
        with wave.open(io.BytesIO(b"".join(chunks))) as wav:
            self.assertEqual(wav.getparams()[:3], (1, 2, 16000))
            self.assertEqual(wav.readframes(wav.getnframes()), pcm)

    async def test_probe(self) -> None:
        self.ws.recv.return_value = '{"type":"ready"}'
        self.assertTrue(await self.asr.ready())
        self.assertEqual(json.loads(self.ws.send.await_args.args[0])["mode"], "probe")
        self.ws.recv.return_value = '{"type":"error"}'
        self.assertFalse(await self.asr.ready())

    async def test_invalid_response(self) -> None:
        for reply in ({"type": "error"}, {"type": "done", "segments": [{"text": 1}]}):
            with self.subTest(reply=reply):
                self.ws.recv.side_effect = ['{"type":"ready"}', json.dumps(reply)]
                with self.assertRaises(RuntimeError):
                    await self.asr.transcribe(bytes(320), 16000)

    async def test_empty_or_invalid_pcm(self) -> None:
        self.assertEqual(await self.asr.transcribe(b"", 16000), "")
        for pcm, rate in ((bytes(1), 16000), (bytes(2), 24000)):
            with self.assertRaises(ValueError):
                await self.asr.transcribe(pcm, rate)
        self.connect.assert_not_called()
