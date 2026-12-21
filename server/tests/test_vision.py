import asyncio
import json
import os
import unittest
from pathlib import Path
from unittest.mock import Mock

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosedError, InvalidStatus

from server.vision_service.app import _RecentFrames, service


class TestRecentFrames(unittest.TestCase):
    def setUp(self):
        self.loop = Mock()
        self.loop.time.return_value = 10.0
        self.camera = Mock(close_code=None)
        self.recent = _RecentFrames(self.loop)

    def test_nearest_and_stream_freshness(self):
        self.recent.add(self.camera, 8.1, b"first")
        self.recent.add(self.camera, 8.5, b"middle")
        self.recent.add(self.camera, 8.8, b"last")
        self.assertEqual(self.recent.nearest(1450), b"middle")
        self.assertEqual(self.recent.nearest(0), b"last")
        self.loop.time.return_value = 10.001
        self.assertIsNone(self.recent.nearest(1450))

    def test_timer_expires_frames_without_new_uploads(self):
        self.recent.add(self.camera, 10.0, b"first")
        self.loop.time.return_value = 11.0
        self.recent.add(self.camera, 11.0, b"last")
        for deadline, remaining in ((12.0, 1), (13.0, 0)):
            when, expire = self.loop.call_at.call_args.args
            self.assertEqual(when, deadline)
            self.loop.time.return_value = when
            expire()
            self.assertEqual(len(self.recent._frames), remaining)
        self.assertIsNone(self.recent._timer)

    def test_frame_count_and_connection_change(self):
        for index in range(25):
            self.recent.add(self.camera, 9.0 + index / 100, bytes([index]))
        self.assertEqual(self.recent.nearest(1800), bytes([1]))
        replacement = Mock(close_code=None)
        self.recent.add(replacement, 10.0, b"new")
        self.recent.disconnect(self.camera)
        self.assertEqual(self.recent.nearest(1800), b"new")
        self.recent.disconnect(replacement)
        self.assertFalse(self.recent._frames)
        self.assertIsNone(self.recent._timer)


class TestVision(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.frames = []

        def detect(frame):
            if frame == b"broken":
                raise ValueError
            self.frames.append(frame)
            return {"kind": "face", "point": [0.2, 0.4]}

        self.calls = []

        def analyze(action, name, frame):
            self.calls.append((action, name, frame))
            if action == "describe":
                return b"jpeg-" + frame
            return {"status": "forgotten" if action == "forget" else "no_face"}

        server = await self.enterAsyncContext(service(
            "127.0.0.1", 0, "a" * 64, detect, None,
            query_key="b" * 64, source="127.0.0.1", analyze=analyze))
        self.url = "ws://127.0.0.1:%s/vision/v1/" % server.sockets[0].getsockname()[1]

    def connect(self, token="a"*64, **kwargs):
        return connect(self.url, additional_headers={"Authorization": "Bearer " + token},
                       proxy=None, **kwargs)

    def query(self, token="b"*64):
        return connect(self.url.replace("/vision/", "/query/"),
                       additional_headers={"Authorization": "Bearer " + token}, proxy=None)

    async def test_query_and_upload_keys_are_separate(self):
        for connection in (self.query("a"*64), self.connect("b"*64)):
            with self.assertRaises(InvalidStatus) as error:
                async with connection:
                    self.fail()
            self.assertEqual(error.exception.response.status_code, 401)

    async def test_lookback_uses_nearest_validated_frame(self):
        async with self.connect() as camera:
            for frame in (b"first", b"last"):
                await camera.send(frame)
                await camera.recv()
            for action, offset, expected in (("describe", 1800, b"first"),
                                             ("gesture", 0, b"last"),
                                             ("objects", 1800, b"first")):
                with self.subTest(action=action):
                    async with self.query() as ws, asyncio.timeout(1):
                        await ws.send(json.dumps({"action": action, "lookback_ms": offset}))
                        reply = await ws.recv()
                    self.assertEqual(self.calls[-1], (action, "", expected))
                    if action == "describe":
                        self.assertEqual(reply, b"jpeg-first")
                    else:
                        self.assertEqual(json.loads(reply), {"status": "no_face"})

    async def test_invalid_lookback_rejected(self):
        for offset in (-1, 1801, True, 1.0, "1", None):
            with self.subTest(offset=offset):
                async with self.query() as ws, asyncio.timeout(1):
                    await ws.send(json.dumps({"action": "gesture", "lookback_ms": offset}))
                    with self.assertRaises(ConnectionClosedError) as error:
                        await ws.recv()
                    self.assertEqual(error.exception.rcvd.code, 1007)
        self.assertFalse(self.calls)

    async def _expect_next_frame(self, camera, action):
        async with self.query() as ws, asyncio.timeout(2):
            await ws.send(json.dumps({"action": action, "lookback_ms": 0}))
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(ws.recv(), 0.05)
            await camera.send(b"next")
            await camera.recv()
            reply = await ws.recv()
            self.assertEqual(self.calls[-1], (action, "", b"next"))
            return reply

    async def test_lookback_ignores_disconnected_camera_and_other_sources(self):
        async with self.connect() as previous:
            await previous.send(b"previous")
            await previous.recv()
        async with self.connect(local_addr=("127.0.0.2", 0)) as other, self.connect() as camera:
            await other.send(b"other")
            await other.recv()
            self.assertEqual(await self._expect_next_frame(camera, "describe"), b"jpeg-next")

    async def test_lookback_cannot_reuse_a_frame_for_identity(self):
        async with self.connect() as camera:
            for action in ("enroll", "identify"):
                await camera.send(b"old")
                await camera.recv()
                await self._expect_next_frame(camera, action)
            async with self.query() as ws, asyncio.timeout(1):
                await ws.send('{"action":"forget","lookback_ms":0}')
                await ws.recv()
            self.assertEqual(self.calls[-1], ("forget", "", None))

    async def test_only_new_frame_returned_and_only_for_description(self):
        async with self.connect() as camera:
            await camera.send(b"old")
            await camera.recv()
            for action in ("describe", "identify"):
                async with self.query() as ws, asyncio.timeout(2):
                    await ws.send(json.dumps({"action": action}))
                    answer = asyncio.create_task(ws.recv())
                    while not answer.done():
                        await camera.send(b"current")
                        await camera.recv()
                    if action == "describe":
                        self.assertEqual(await answer, b"jpeg-current")
                    else:
                        self.assertEqual(json.loads(await answer), {"status": "no_face"})
        self.assertEqual(self.calls, [("describe", "", b"current"), ("identify", "", b"current")])

    async def test_no_camera_does_not_block_deletion_or_reuse_a_frame(self):
        async with self.query() as ws:
            await ws.send(json.dumps({"action": "forget", "name": "Тест"}))
            self.assertEqual(json.loads(await ws.recv()), {"status": "forgotten"})
        self.assertEqual(self.calls, [("forget", "Тест", None)])
        async with self.query() as ws, asyncio.timeout(4):
            await ws.send('{"action":"describe"}')
            self.assertEqual(json.loads(await ws.recv()), {"status": "offline"})

    async def test_cancel_before_camera_frame_does_not_enroll(self):
        async with self.query() as ws:
            await ws.send('{"action":"enroll","name":"Test"}')
        async with self.connect() as camera:
            for _ in range(3):
                await camera.send(b"next")
                await camera.recv()
        self.assertFalse(self.calls)

    async def test_auth_before_detection(self):
        with self.assertRaises(InvalidStatus) as error:
            async with self.connect("wrong"):
                self.fail()
        self.assertEqual(error.exception.response.status_code, 401)
        self.assertFalse(self.frames)

    async def test_binary(self):
        async with self.connect() as ws:
            for f in [b"1", b"2"]:
                await ws.send(f)
                self.assertEqual(json.loads(await ws.recv()), {"kind": "face", "point": [0.2, 0.4]})
        self.assertEqual(self.frames, [b"1", b"2"])

    async def test_bad_frame(self):
        for data, code in (("text", 1003), (b"broken", 1007), (bytes(262145), 1009)):
            async with self.connect() as ws:
                await ws.send(data)
                with self.assertRaises(ConnectionClosedError) as error:
                    await ws.recv()
                self.assertEqual(error.exception.rcvd.code, code)
        self.assertFalse(self.frames)


@unittest.skipUnless(os.environ.get("VASYA_TEST_VISION_MODELS"), "нужны модели OpenCV Zoo")
class TestDetector(unittest.TestCase):
    def test_description_restores_missing_mjpeg_huffman_tables(self):
        import cv2
        import numpy as np
        from server.vision_service.analysis import Analysis
        from server.vision_service.detector import Detector
        frame = np.zeros((480, 640, 3), np.uint8)
        data = cv2.imencode(".jpg", frame)[1].tobytes()
        while (i := data.find(b"\xff\xc4")) >= 0:
            data = data[:i] + data[i + 2 + int.from_bytes(data[i + 2:i + 4], "big"):]
        analyzer = Mock(detector=Detector)
        result = Analysis.__call__(analyzer, "describe", "", data)
        self.assertIn(b"\xff\xc4", result)
        self.assertLessEqual(len(result), 256 * 1024)
        np.testing.assert_array_equal(Detector.decode(result), frame)

    def test_images(self):
        import cv2
        import numpy as np
        from server.vision_service.detector import Detector
        detect = Detector(Path(os.environ["VASYA_TEST_VISION_MODELS"]))

        def jpeg(height):
            return cv2.imencode(".jpg", np.zeros((height, 640, 3), np.uint8))[1].tobytes()

        self.assertEqual(detect(jpeg(480)), {"kind": "none", "point": None})
        for data in (b"broken", b"\xff\xd8\xff\xd9", jpeg(100)):
            with self.assertRaises(ValueError):
                detect(data)
