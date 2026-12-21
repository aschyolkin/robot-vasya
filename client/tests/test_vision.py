"""Передача JPEG и потеря цели, без реального микрофона и камеры."""

import asyncio
import json
import os
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import vision


class TestVision(unittest.IsolatedAsyncioTestCase):
    def test_preview_absorbs_jitter_but_never_plays_a_backlog(self):
        self.addCleanup(vision.set_preview, False)
        vision.set_preview(True)
        with patch.object(vision.time, "monotonic", return_value=1.0):
            vision._publish(b"first", 0.90)
            vision._publish(b"second", 0.99)
            self.assertEqual(vision.preview(), b"first")
            self.assertEqual(vision.preview(), b"second")
            self.assertEqual(vision.preview(), b"second")
        with patch.object(vision.time, "monotonic", return_value=2.0):
            vision._publish(b"skipped", 1.5)
            vision._publish(b"late", 1.7)
            vision._publish(b"current", 2.0)
            self.assertEqual(vision.preview(), b"current")
            vision._publish(None, 0)
            self.assertIsNone(vision.preview())

    async def test_preview_gets_only_acknowledged_frames_and_never_stale(self):
        from unittest.mock import AsyncMock
        self.addCleanup(vision.set_preview, False)
        frames = asyncio.Queue()
        ws = AsyncMock()
        release = asyncio.Event()
        sent = asyncio.Event()
        async def ack():
            sent.set()
            await release.wait()
            return '{"kind":"none","point":null}'
        ws.recv.side_effect = ack
        jpeg = b"source bytes"
        with patch.object(vision, "_latest", None):
            vision.set_preview(True)
            task = asyncio.create_task(vision.track(ws, frames, lambda: True))
            try:
                frames.put_nowait(jpeg)
                await asyncio.wait_for(sent.wait(), 1)
                self.assertIsNone(vision.preview())
                release.set()
                await asyncio.sleep(0)
                self.assertIs(vision.preview(), jpeg)
                ws.send.assert_awaited_once_with(jpeg)
                now = vision.time.monotonic()
                with patch.object(vision.time, "monotonic", return_value=now + 2):
                    self.assertIsNone(vision.preview())
                vision._publish(jpeg, now)
                vision.set_preview(False)
                self.assertIsNone(vision.preview())
                vision._publish(jpeg, now)
                vision.set_preview(True)
                self.assertIsNone(vision.preview())
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    def test_off_by_default(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(vision.start(None, None, threading.Event()))
            self.assertIsNone(vision.sample())

    def test_results(self):
        for kind in ("face", "person"):
            self.assertEqual(vision.parse_target(json.dumps({"kind": kind, "point": [0, 0.2]})), (0, 0.2))
        for point in ([2, 0], [0, True], [float("nan"), 1], [0], "00"):
            with self.assertRaises(ValueError):
                vision.parse_target(json.dumps({"kind": "face", "point": point}))

    def test_stale_target(self):
        with patch.object(vision, "_latest", (10, (0.5, 0.4))), patch.object(vision.time, "monotonic") as now:
            now.return_value = 10.2
            self.assertEqual(vision.sample(), (True, (0.5, 0.4)))
            now.return_value = 11
            self.assertEqual(vision.sample(), (True, None))
            now.return_value = 13
            self.assertEqual(vision.sample(), (False, None))

    async def test_only_latest_frame(self):
        reader = asyncio.StreamReader()
        frames = asyncio.Queue(maxsize=1)
        for f in (b"first", b"second", b"third"):
            reader.feed_data(len(f).to_bytes(4, "big") + f)
        reader.feed_eof()
        with self.assertRaises(asyncio.IncompleteReadError):
            await vision.read_frames(reader, frames)
        self.assertEqual(frames.get_nowait(), b"third")

    async def test_bad_length(self):
        reader = asyncio.StreamReader()
        reader.feed_data((262145).to_bytes(4, "big"))
        with self.assertRaises(ValueError):
            await vision.read_frames(reader, asyncio.Queue(maxsize=1))
